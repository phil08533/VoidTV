HELLO! :D 

This app is a netflix style application for public domain movies. 

File Explanation
-------------------------------------------------------
scraper - python scraper that scrapes movies
app.js - different functions to run the background json retreval. 
manifest - for making it downloadable on anadroid 
index.html - homepage 
CSS - normal css
sw.js - enables the chrome install popup 


Curated catalog import
----------------------
- `verified_public_domain_movies.json` is the live catalog loaded by the site.
- `curated_catalog_candidates.json` contains the titles queued for exact Internet Archive source matching.
- `import_curated_catalog.py` searches Archive by exact title/year, checks item metadata and playable video files, and merges unambiguous matches into the live catalog.
- Ambiguous matches and unresolved titles are written to `curated_import_review.json`.
- Newly imported records are marked `edition_copy_review_required: true`. The underlying film may be public domain while a particular scan's added music, restoration, subtitles, or other additions may have separate rights.
- The GitHub Actions workflow runs when the curated candidate list or importer changes. It commits successful catalog additions automatically.
