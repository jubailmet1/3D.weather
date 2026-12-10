name: Backtest
on:
  workflow_dispatch:

permissions:
  contents: write
  actions: write

jobs:
  backtest:
    runs-on: ubuntu-latest
    timeout-minutes: 90
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - run: python backtest.py
      - name: Save result
        run: |
          git config user.name "github-actions"
          git config user.email "github-actions@users.noreply.github.com"
          git add data/backtest.html data/backtest.json
          git diff --cached --quiet || (git commit -m "backtest result" && git pull --rebase && git push)
      - name: Publish site
        env:
          GH_TOKEN: ${{ github.token }}
        run: gh workflow run run.yml --ref main
