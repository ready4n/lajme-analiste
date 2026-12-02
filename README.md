# Lajme – Analistë (iPhone)

Web-app për iPhone (instalohet nga Safari → Share → **Add to Home Screen**).

- `config.json` – emrat dhe ticker-at që ndiqen (ndryshohen edhe nga aplikacioni, me token GitHub)
- `scripts/fetch_news.py` – mbledh lajmet nga Google News RSS → `news.json`
- `.github/workflows/news.yml` – ekzekutohet çdo 30 min, me 🔄 nga aplikacioni dhe pas çdo ndryshimi; publikon në GitHub Pages
- `site/` – aplikacioni (HTML), lista e ticker-ave US (`tickers.tsv`), ikonat

Linku: https://ready4n.github.io/lajme-analiste/
