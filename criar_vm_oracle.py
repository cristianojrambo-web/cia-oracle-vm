"""Pede à Oracle (Always Free) a máquina "cia" até conseguir.

São Paulo vive sem vaga para VM.Standard.A1.Flex ("Out of host capacity").
Este programa tenta de tempos em tempos pela API, sem depender do painel
(cujo login expira), e para sozinho quando a máquina é criada.

Configuração: ~/.oci/config (perfil DEFAULT) + chave ~/.oci/oci_api_key.pem.
Nada secreto fica neste arquivo.

Uso:
    .venv/Scripts/python infra/criar_vm_oracle.py            # tenta até conseguir
    .venv/Scripts/python infra/criar_vm_oracle.py --checar   # só mostra o que usaria

Só cria recursos "Always Free": 4 OCPU / 24 GB Ampere A1, disco 100 GB, VPU 10.
Numa conta Free Tier a Oracle recusa qualquer coisa paga, então não há cobrança.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from pathlib import Path

import oci

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "dados" / "oracle_vm.json"
LOG = RAIZ / "dados" / "oracle_vm.log"

NOME = "cia"
SHAPE = "VM.Standard.A1.Flex"
OCPUS = 4
MEMORIA_GB = 24
DISCO_GB = 100
VPU = 10
VCN_NOME = "cia-rede"
SSH_PUB = Path(os.environ.get("SSH_PUB_FILE", Path.home() / ".ssh" / "oracle_cia.pub"))
SAIDA = Path(os.environ.get("SAIDA_JSON", SAIDA))
LOG = Path(os.environ.get("LOG_FILE", LOG))

log = logging.getLogger("oracle")


def _clientes():
    cfg = oci.config.from_file()
    oci.config.validate_config(cfg)
    return (
        cfg,
        oci.identity.IdentityClient(cfg),
        oci.core.ComputeClient(cfg),
        oci.core.VirtualNetworkClient(cfg),
    )


def _preparar(cfg, ident, comp, rede) -> dict:
    tenancy = cfg["tenancy"]
    ads = ident.list_availability_domains(tenancy).data
    if not ads:
        raise SystemExit("Nenhum availability domain encontrado.")
    ad = ads[0].name

    vcns = [v for v in rede.list_vcns(tenancy).data
            if v.display_name == VCN_NOME and v.lifecycle_state == "AVAILABLE"]
    if not vcns:
        raise SystemExit(f"Rede '{VCN_NOME}' não encontrada.")
    subnets = [s for s in rede.list_subnets(tenancy, vcn_id=vcns[0].id).data
               if not s.prohibit_public_ip_on_vnic and s.lifecycle_state == "AVAILABLE"]
    if not subnets:
        raise SystemExit(f"Sub-rede pública da '{VCN_NOME}' não encontrada.")

    imgs = comp.list_images(
        tenancy, operating_system="Canonical Ubuntu", operating_system_version="24.04",
        shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC",
    ).data
    imgs = [i for i in imgs if "Minimal" not in i.display_name]
    if not imgs:
        raise SystemExit("Imagem Ubuntu 24.04 para Ampere não encontrada.")

    return {
        "tenancy": tenancy, "ad": ad, "subnet": subnets[0].id,
        "subnet_nome": subnets[0].display_name,
        "imagem": imgs[0].id, "imagem_nome": imgs[0].display_name,
    }


def _ja_existe(comp, tenancy):
    for inst in comp.list_instances(tenancy).data:
        if inst.display_name == NOME and inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return inst
    return None


def _ip_publico(comp, rede, tenancy, inst_id) -> str | None:
    for att in comp.list_vnic_attachments(tenancy, instance_id=inst_id).data:
        vnic = rede.get_vnic(att.vnic_id).data
        if vnic.public_ip:
            return vnic.public_ip
    return None


def _salvar(comp, rede, tenancy, inst):
    inst = oci.wait_until(comp, comp.get_instance(inst.id), "lifecycle_state", "RUNNING",
                          max_wait_seconds=900).data
    ip = None
    for _ in range(30):
        ip = _ip_publico(comp, rede, tenancy, inst.id)
        if ip:
            break
        time.sleep(10)
    dados = {"id": inst.id, "nome": inst.display_name, "estado": inst.lifecycle_state,
             "ip_publico": ip, "usuario_ssh": "ubuntu"}
    SAIDA.parent.mkdir(exist_ok=True)
    SAIDA.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("✅ MÁQUINA PRONTA: %s  IP público: %s", inst.display_name, ip)
    return dados


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--checar", action="store_true", help="só valida a configuração")
    ap.add_argument("--intervalo", type=int, default=180, help="segundos entre tentativas")
    ap.add_argument("--uma-vez", action="store_true",
                    help="tenta só uma vez (GitHub Actions); sai com código 0 se criou/já existe, 3 se sem vaga")
    a = ap.parse_args()

    LOG.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(LOG, encoding="utf-8")],
    )
    cfg, ident, comp, rede = _clientes()
    p = _preparar(cfg, ident, comp, rede)
    log.info("Configuração: %s | %s | %s OCPU / %s GB | disco %s GB | %s | %s",
             p["ad"], SHAPE, OCPUS, MEMORIA_GB, DISCO_GB, p["subnet_nome"], p["imagem_nome"])

    existente = _ja_existe(comp, p["tenancy"])
    if existente:
        log.info("Já existe a máquina '%s' (%s).", NOME, existente.lifecycle_state)
        _salvar(comp, rede, p["tenancy"], existente)
        return
    if a.checar:
        log.info("Checagem ok, nada criado.")
        return

    detalhes = oci.core.models.LaunchInstanceDetails(
        compartment_id=p["tenancy"],
        availability_domain=p["ad"],
        display_name=NOME,
        shape=SHAPE,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=OCPUS, memory_in_gbs=MEMORIA_GB),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=p["imagem"], boot_volume_size_in_gbs=DISCO_GB, boot_volume_vpus_per_gb=VPU),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=p["subnet"], assign_public_ip=True),
        metadata={"ssh_authorized_keys": SSH_PUB.read_text().strip()},
    )

    tentativa = 0
    espera = a.intervalo
    while True:
        tentativa += 1
        try:
            inst = comp.launch_instance(detalhes).data
            log.info("Tentativa %d: aceita! Aguardando a máquina ligar...", tentativa)
            _salvar(comp, rede, p["tenancy"], inst)
            return
        except oci.exceptions.ServiceError as e:
            msg = (e.message or "").lower()
            if "capacity" in msg:
                espera = a.intervalo
                log.info("Tentativa %d: sem vaga (Out of capacity).", tentativa)
            elif e.status == 429:
                espera = min(espera * 2, 900)
                log.info("Tentativa %d: muitas tentativas (429), esperando %ds.", tentativa, espera)
            elif e.status in (500, 502, 503, 504):
                log.info("Tentativa %d: erro temporário da Oracle (%s).", tentativa, e.status)
            else:
                log.error("Tentativa %d: erro inesperado %s %s — parando.", tentativa, e.status, e.message)
                raise
        except (oci.exceptions.RequestException, ConnectionError) as e:
            log.info("Tentativa %d: sem conexão (%s).", tentativa, type(e).__name__)
        if a.uma_vez:
            sys.exit(4 if espera > a.intervalo else 3)
        time.sleep(espera + random.randint(0, 30))


if __name__ == "__main__":
    main()
