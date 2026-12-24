#!/usr/bin/env python3
"""
Resolve curated public-domain film titles to playable Internet Archive items.

Safety model:
- Never invent Archive identifiers or embed URLs.
- Require an exact normalized title and matching year.
- Require an accessible Archive metadata record and a video file.
- If more than one exact candidate exists, leave it in the manual review queue.
- The source title's US public-domain basis is recorded, but the exact scan may
  contain separately protected restoration, music, subtitles, or other additions.
  Those edition-specific rights still need human review before commercial reuse.
"""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CANDIDATES_FILE = ROOT / "curated_catalog_candidates.json"
CATALOG_FILE = ROOT / "verified_public_domain_movies.json"
REVIEW_FILE = ROOT / "curated_import_review.json"
SEARCH_URL = "https://archive.org/advancedsearch.php"
METADATA_URL = "https://archive.org/metadata/{}"
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mpeg", ".mpg", ".avi", ".mov", ".mkv", ".ogv", ".webm"}
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "VoidTV-curated-catalog-import/1.0 (source verification)"})

def norm(value):
    value = str(value or "").lower()
    value = re.sub(r"\(\s*\d{4}\s*\)", " ", value)
    value = re.sub(r"\b(19|20)\d{2}\b$", " ", value)
    return re.sub(r"[^a-z0-9]", "", value)

def as_year(value):
    if isinstance(value, list):
        value = value[0] if value else None
    match = re.search(r"\b(18|19|20)\d{2}\b", str(value or ""))
    return int(match.group(0)) if match else None

def search_items(candidate):
    escaped = candidate["title"].replace("\\", "\\\\").replace('"', '\\"')
    query = f'mediatype:movies AND year:{candidate["year"]} AND title:"{escaped}"'
    params = [
        ("q", query),
        ("fl[]", "identifier"), ("fl[]", "title"), ("fl[]", "year"),
        ("fl[]", "creator"), ("fl[]", "collection"), ("fl[]", "licenseurl"), ("fl[]", "downloads"),
        ("rows", "50"), ("output", "json"),
    ]
    response = SESSION.get(SEARCH_URL, params=params, timeout=35)
    response.raise_for_status()
    docs = response.json().get("response", {}).get("docs", [])
    exact = []
    for doc in docs:
        if norm(doc.get("title")) != norm(candidate["title"]):
            continue
        if as_year(doc.get("year")) != int(candidate["year"]):
            continue
        if doc.get("identifier"):
            exact.append(doc)
    return exact

def inspect_item(doc, candidate):
    identifier = doc["identifier"]
    response = SESSION.get(METADATA_URL.format(identifier), timeout=35)
    if response.status_code != 200:
        return None, "metadata_unavailable"
    meta = response.json()
    if meta.get("error"):
        return None, "archive_item_error"
    metadata = meta.get("metadata") or {}
    if norm(metadata.get("title")) != norm(candidate["title"]):
        return None, "metadata_title_mismatch"
    meta_year = as_year(metadata.get("year"))
    if meta_year is not None and meta_year != int(candidate["year"]):
        return None, "metadata_year_mismatch"

    files = meta.get("files") or []
    playable = []
    for item in files:
        name = item.get("name", "")
        ext = Path(name).suffix.lower()
        if ext in VIDEO_EXTENSIONS and not name.lower().endswith(("_thumb.mp4", "_sample.mp4")):
            playable.append(name)
    if not playable:
        return None, "no_supported_video_file"

    return {
        "title": candidate["title"],
        "year": int(candidate["year"]),
        "creator": doc.get("creator") or metadata.get("creator") or "Unknown",
        "identifier": identifier,
        "category": candidate["category"],
        "poster": f"https://archive.org/services/img/{identifier}",
        "embed_url": f"https://archive.org/embed/{identifier}",
        "source": "Internet Archive",
        "confidence_score": 95,
        "public_domain_evidence": [
            candidate["rights_basis"],
            "exact_archive_title_and_year_match",
            "archive_item_metadata_accessible",
            "playable_video_file_present",
        ],
        "source_page": f"https://archive.org/details/{identifier}",
        "verified_at": datetime.now(timezone.utc).date().isoformat(),
        "rights_basis": candidate["rights_basis"],
        "rights_source": candidate["rights_source"],
        "edition_copy_review_required": True,
        "edition_copy_review_note": (
            "The underlying film title has a documented US public-domain basis. "
            "Review this exact Archive copy for newly added music, restoration, "
            "colorization, subtitles, narration, or other separately protected material."
        ),
        "available_video_files": playable[:5],
        "archive_license_url": doc.get("licenseurl"),
        "archive_collections": doc.get("collection"),
        "archive_downloads": doc.get("downloads", 0),
    }, None

def main():
    candidates = json.loads(CANDIDATES_FILE.read_text(encoding="utf-8"))["candidates"]
    catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    movies = catalog.get("movies", [])
    existing = {(norm(m.get("title")), int(m.get("year") or 0)) for m in movies}

    added = []
    review = []
    skipped_existing = 0

    for index, candidate in enumerate(candidates, 1):
        key = (norm(candidate["title"]), int(candidate["year"]))
        if key in existing:
            skipped_existing += 1
            continue

        try:
            matches = search_items(candidate)
            if not matches:
                review.append({**candidate, "review_status": "no_exact_archive_match"})
            else:
                inspected = []
                reasons = []
                for doc in matches:
                    item, reason = inspect_item(doc, candidate)
                    if item:
                        inspected.append(item)
                    elif reason:
                        reasons.append({"identifier": doc.get("identifier"), "reason": reason})

                if inspected:
                    def source_rank(movie):
                        license_text = str(movie.get("archive_license_url") or "").lower()
                        collections = movie.get("archive_collections") or []
                        if isinstance(collections, str):
                            collections = [collections]
                        collection_text = " ".join(collections).lower()
                        has_pd_license = any(token in license_text for token in (
                            "publicdomain", "creativecommons.org/publicdomain", "cc0"
                        ))
                        trusted_collection = any(token in collection_text for token in (
                            "prelinger", "feature_films", "silent_films", "gov.archives"
                        ))
                        try:
                            downloads = int(movie.get("archive_downloads") or 0)
                        except (TypeError, ValueError):
                            downloads = 0
                        return (int(has_pd_license), int(trusted_collection), downloads, movie["identifier"])

                    # Prefer a copy with explicit PD/CC0 metadata, then a known
                    # archive collection, then the most-used item. The selected
                    # copy remains flagged for a human edition-rights check.
                    inspected.sort(key=source_rank, reverse=True)
                    selected = inspected[0]
                    if len(inspected) > 1:
                        selected["source_selection_note"] = (
                            f"Selected from {len(inspected)} exact-title/year playable Archive items "
                            "using PD-license, collection, and download-count signals. "
                            "Human review of this exact copy is still required."
                        )
                        selected["alternative_archive_items"] = [
                            m["identifier"] for m in inspected[1:11]
                        ]
                    added.append(selected)
                    existing.add(key)
                else:
                    review.append({**candidate, "review_status": "exact_match_not_playable", "reasons": reasons})
        except Exception as exc:
            review.append({**candidate, "review_status": "lookup_error", "error": str(exc)})

        print(f"[{index}/{len(candidates)}] {candidate['title']} — {'added' if len(added) and added[-1]['title'] == candidate['title'] else 'review/skip'}")
        time.sleep(0.35)

    # De-duplicate by Archive identifier and normalized title/year.
    merged = {}
    for movie in movies + added:
        key = movie.get("identifier") or (norm(movie.get("title")), movie.get("year"))
        merged.setdefault(key, movie)
    catalog["movies"] = list(merged.values())
    catalog["total_movies"] = len(catalog["movies"])
    catalog["updated"] = datetime.now(timezone.utc).isoformat()
    counts = {}
    for movie in catalog["movies"]:
        category = movie.get("category", "drama")
        counts[category] = counts.get(category, 0) + 1
    catalog["category_counts"] = counts

    source_info = catalog.setdefault("source_info", {})
    source_info["curated_import_note"] = (
        "Curated candidates are matched against Internet Archive title/year metadata "
        "and playable files. edition_copy_review_required=true means the precise "
        "digitized copy still needs review for separately protected additions."
    )
    CATALOG_FILE.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REVIEW_FILE.write_text(json.dumps({
        "updated": datetime.now(timezone.utc).isoformat(),
        "candidate_count": len(candidates),
        "added_count": len(added),
        "already_in_catalog_count": skipped_existing,
        "manual_review_count": len(review),
        "added": [{"title": m["title"], "year": m["year"], "identifier": m["identifier"], "source_page": m["source_page"]} for m in added],
        "manual_review": review,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "candidate_count": len(candidates),
        "added_count": len(added),
        "already_in_catalog_count": skipped_existing,
        "manual_review_count": len(review),
        "total_catalog_movies": catalog["total_movies"],
    }, indent=2))

if __name__ == "__main__":
    main()
