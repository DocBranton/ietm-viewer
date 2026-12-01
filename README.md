# ietm-viewer

An S1000D IETM (Interactive Electronic Technical Manual) viewer. Parses S1000D
data modules and publication modules, renders them as a navigable web manual,
and converts CGM graphics to SVG/PNG.

## Structure

- `server.js` — Node web server (serves the UI and manual content)
- `ui/` — browser frontend (HTML/CSS/JS)
- `lib/` — S1000D corpus indexing, XML parsing, and rendering modules
- `cgmkit/` — Python CGM → SVG/PNG converter (requires Pillow)
- `corpuses/` — manual corpora; includes a small `Sample` corpus
- `app.yaml`, `requirements.txt` — deployment configuration for a Databricks App

## Running locally

```sh
npm install          # installs the single runtime dependency (sax)
pip install -r requirements.txt
node server.js       # serves on PORT (default 8000); set CORPUS_NAME to choose a corpus
```

## Running as a Databricks App

Deployed from this directory with `databricks apps deploy ietm-viewer`.
