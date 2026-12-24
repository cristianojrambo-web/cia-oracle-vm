# cia-oracle-vm

Pede à Oracle Cloud (Always Free, São Paulo) a máquina `cia` — 4 OCPU / 24 GB Ampere A1,
Ubuntu 24.04, disco 100 GB — até haver vaga ("Out of host capacity").

Roda no GitHub Actions: cada execução fica ~5h40 tentando a cada 5 min (15 min se a Oracle pedir calma) e se religa sozinha no fim
Quando consegue, abre uma issue com o IP público e desliga o próprio workflow.

Secrets do repositório: `OCI_USER`, `OCI_FINGERPRINT`, `OCI_TENANCY`, `OCI_KEY` (chave privada PEM).
`oracle_cia.pub` é só a chave SSH **pública** da máquina.

Conta Free Tier: a Oracle recusa qualquer recurso pago, então não há cobrança.
