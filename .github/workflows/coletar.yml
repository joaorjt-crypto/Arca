name: Coletar partidas

on:
  schedule:
    - cron: "17 * * * *"
  workflow_dispatch:
    inputs:
      paginas:
        description: "Páginas de histórico por conta (1 = últimas 10 partidas; use 2 ou 3 para buscar partidas mais antigas)"
        required: false
        default: "1"

permissions:
  contents: write

concurrency:
  group: coletar
  cancel-in-progress: false

jobs:
  coletar:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Buscar partidas na HenrikDev
        env:
          HENRIK_API_KEY: ${{ secrets.HENRIK_API_KEY }}
          PAGINAS: ${{ github.event.inputs.paginas || '1' }}
        run: python robo/coletar.py

      - name: Salvar no repositório
        run: |
          git config user.name "arca-robo"
          git config user.email "arca-robo@users.noreply.github.com"
          git add data/partidas.json
          if git diff --cached --quiet; then
            echo "Nada novo."
            exit 0
          fi
          git commit -m "Partidas atualizadas"
          # Se alguém mexeu no repositório enquanto o robô rodava, junta as mudanças.
          # Em conflito no partidas.json vale a versão do robô (ele já parte do arquivo anterior).
          for tentativa in 1 2 3; do
            git pull --rebase -X theirs && git push && exit 0
            git rebase --abort 2>/dev/null || true
            sleep 5
          done
          echo "Não foi possível salvar depois de 3 tentativas."
          exit 1
