from __future__ import annotations

import copy
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

import requests
from dotenv import load_dotenv
from flask import Flask, redirect, render_template, request, url_for


load_dotenv(Path(__file__).resolve().with_name(".env"), override=True)

app = Flask(__name__, static_folder="styles", static_url_path="/styles")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

def deepl_response_json(response: requests.Response, operation: str) -> dict[str, Any]:
    try:
        return response.json()
    except ValueError as exc:
        body = response.text.strip()[:180] or "empty response body"
        raise ValueError(
            f"DeepL returned a non-JSON response while {operation} (HTTP {response.status_code}). "
            f"Check that your DeepL API key and API plan are correct. Response: {body}"
        ) from exc

TEXT_FIELDS = {
    "title", "description", "body", "content", "text", "question", "answer",
    "options", "caption", "alt_text", "transcript", "example", "feedback", "hint",
    "learning_approach", "prerequisites", "prompt", "deliverable", "criterion",
    "criteria", "rubric", "instructions", "objective", "objectives", "outcomes",
    "overview", "summary", "steps", "task", "scenario", "context",
    "success_criteria", "submission_instructions", "grading_criteria",
    "level", "course_level", "estimated_minutes", "duration", "assignment",
    "expected_deliverable", "learning_objective", "learning_objectives", "target_audience",
    "concepts", "lessons", "lesson", "teaching_approach", "activity", "activities",
    "explanation", "concept", "reason", "recommendation", "recommendation_reason", "examples", "questions",
    "quiz", "assessment", "source_module", "module_description",
}


def context_for(profile: dict[str, str]) -> str:
    notes = profile.get("notes", "").strip()
    return (
        f"Target locale: {profile.get('locale') or profile['target_language']}. "
        f"Audience: {profile.get('audience') or 'General audience'}. "
        f"Tone: {profile.get('tone') or 'Clear and natural'}. "
        f"Adaptation notes: {notes}"
    )


def normalize_field_key(value: Any) -> str:
    key = "".join(("_" + char.lower()) if char.isupper() else char for char in str(value))
    return key.lstrip("_").replace("-", "_").replace(" ", "_")


app.jinja_env.filters["field_key"] = normalize_field_key


def collect_text(node: Any, path: list[Any] | None = None, result: list[tuple[list[Any], str]] | None = None):
    path = path or []
    result = result if result is not None else []
    if isinstance(node, dict):
        for key, value in node.items():
            child_path = path + [key]
            normalized_key = normalize_field_key(key)
            if normalized_key in TEXT_FIELDS and isinstance(value, str):
                if value.strip():
                    result.append((child_path, value))
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    if normalized_key in TEXT_FIELDS and isinstance(item, str) and item.strip():
                        result.append((child_path + [index], item))
                    else:
                        collect_text(item, child_path + [index], result)
            else:
                collect_text(value, child_path, result)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            collect_text(value, path + [index], result)
    return result


def set_path(node: Any, path: list[Any], text: str) -> None:
    current = node
    for part in path[:-1]:
        current = current[part]
    current[path[-1]] = text


def deepl_translate(texts: list[str], profile: dict[str, str]) -> list[str]:
    key = os.getenv("DEEPL_AUTH_KEY", "").strip()
    if not key or key == "put_your_deepl_api_key_here":
        raise ValueError("DeepL key is not configured. Add DEEPL_AUTH_KEY to your .env file, or use Preview course.")

    base_url = os.getenv("DEEPL_API_BASE_URL", "https://api-free.deepl.com").rstrip("/")
    payload: dict[str, Any] = {
        "text": texts,
        "source_lang": profile.get("source_language") or "EN",
        "target_lang": profile["target_language"],
        "context": context_for(profile),
    }
    glossary_id = profile.get("glossary_id", "").strip()
    if glossary_id:
        payload["glossary_id"] = glossary_id

    response = requests.post(
        f"{base_url}/v2/translate",
        headers={"Authorization": f"DeepL-Auth-Key {key}"},
        json=payload,
        timeout=60,
    )
    if not response.ok:
        raise ValueError(f"DeepL returned {response.status_code}: {response.text[:400]}")
    translations = deepl_response_json(response, "translating course text").get("translations", [])
    if len(translations) != len(texts):
        raise ValueError("DeepL returned an unexpected number of translated fields.")
    return [item["text"] for item in translations]


DISPLAY_LABELS = {
    "course_kicker": "Learning course",
    "level": "Level",
    "estimated_minutes": "Estimated Minutes",
    "duration": "Duration",
    "learning_approach": "Learning Approach",
    "prerequisites": "Prerequisites",
    "assignment": "Assignment",
    "prompt": "Prompt",
    "deliverable": "Deliverable",
    "expected_deliverable": "Expected Deliverable",
    "rubric": "Rubric",
    "criterion": "Criterion",
    "criteria": "Criteria",
    "description": "Description",
    "instructions": "Instructions",
    "concepts": "Concepts",
    "lesson": "Lesson",
    "lessons": "Lessons",
    "teaching_approach": "Teaching Approach",
    "activity": "Activity",
    "activities": "Activities",
    "explanation": "Explanation",
    "concept": "Concept",
    "reason": "Reason",
    "recommendation": "Recommendation",
    "recommendation_reason": "Recommendation Reason",
    "questions": "Questions",
    "quiz": "Quiz",
    "assessment": "Assessment",
    "source_module": "Source Module",
    "module_description": "Module Description",
    "objectives": "Objectives",
    "content": "Content",
    "knowledge_check": "Knowledge Check",
    "question": "Question",
    "options": "Options",
}


def translate_display_labels(profile: dict[str, str]) -> dict[str, str]:
    translated = deepl_translate(list(DISPLAY_LABELS.values()), profile)
    return dict(zip(DISPLAY_LABELS, translated))


class GlossaryLimitReached(ValueError):
    pass
class GlossaryNotSupported(ValueError):
    pass


def create_deepl_glossary(name: str, source_language: str, target_language: str, raw_terms: str) -> tuple[str, int, bool]:
    key = os.getenv("DEEPL_AUTH_KEY", "").strip()
    if not key or key == "put_your_deepl_api_key_here":
        raise ValueError("DeepL key is not configured. Add DEEPL_AUTH_KEY to your .env file first.")

    terms: list[tuple[str, str]] = []
    seen_sources: set[str] = set()
    for line_number, raw_line in enumerate(raw_terms.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            source, target = line.split("\t", 1)
        elif "=>" in line:
            source, target = line.split("=>", 1)
        else:
            raise ValueError(f"Term line {line_number} must use Source => Target (or a tab between terms).")
        source, target = source.strip(), target.strip()
        if not source or not target:
            raise ValueError(f"Term line {line_number} has an empty source or target.")
        normalized = source.casefold()
        if normalized in seen_sources:
            raise ValueError(f"Duplicate source term on line {line_number}: {source}")
        seen_sources.add(normalized)
        terms.append((source, target))
    if not terms:
        raise ValueError("Enter at least one source/target term pair.")

    base_url = os.getenv("DEEPL_API_BASE_URL", "https://api-free.deepl.com").rstrip("/")
    headers = {"Authorization": f"DeepL-Auth-Key {key}"}
    glossary_name = name.strip() or "Course glossary"
    source_code = source_language.strip().lower()
    target_code = target_language.strip().lower()

    listed = requests.get(f"{base_url}/v2/glossaries", headers=headers, timeout=60)
    if not listed.ok:
        raise ValueError(f"DeepL glossary lookup failed ({listed.status_code}): {listed.text[:400]}")
    glossaries = deepl_response_json(listed, "looking up glossaries").get("glossaries", [])
    existing = next((glossary for glossary in glossaries
        if glossary.get("name") == glossary_name
        and str(glossary.get("source_lang", "")).lower() == source_code
        and str(glossary.get("target_lang", "")).lower() == target_code), None)
    if existing:
        return existing["glossary_id"], len(terms), bool(existing.get("ready", True))

    response = requests.post(
        f"{base_url}/v2/glossaries",
        headers=headers,
        json={
            "name": glossary_name,
            "source_lang": source_code,
            "target_lang": target_code,
            "entries": "\n".join(f"{source}\t{target}" for source, target in terms),
            "entries_format": "tsv",
        },
        timeout=60,
    )
    if not response.ok:
        if response.status_code == 400 and "unsupported glossary source and target language pair" in response.text.lower():
            raise GlossaryNotSupported(
                f"DeepL does not support glossaries for {source_code.upper()} to {target_code.upper()}. "
                "The course can still be translated without a glossary."
            )
        if response.status_code == 456:
            desired_pairs = {(source.casefold(), target.casefold()) for source, target in terms}
            for glossary in glossaries:
                if (
                    str(glossary.get("source_lang", "")).lower() != source_code
                    or str(glossary.get("target_lang", "")).lower() != target_code
                ):
                    continue
                glossary_id = glossary.get("glossary_id", "")
                entries_response = requests.get(
                    f"{base_url}/v2/glossaries/{glossary_id}/entries",
                    headers={**headers, "Accept": "text/tab-separated-values"},
                    timeout=60,
                )
                if not entries_response.ok:
                    continue
                # DeepL's glossary-entries endpoint returns TSV text, not JSON.
                stored_entries = entries_response.text
                stored_pairs = set()
                for row in stored_entries.splitlines():
                    if "\t" in row:
                        source, target = row.split("\t", 1)
                        stored_pairs.add((source.strip().casefold(), target.strip().casefold()))
                if desired_pairs.issubset(stored_pairs):
                    return glossary_id, len(terms), bool(glossary.get("ready", True))
            raise GlossaryLimitReached(
                f"DeepL refused to create another glossary (HTTP 456). The API key loaded from this app's .env "
                f"can see {len(glossaries)} existing glossaries, and none contains all of this course's term pairs. "
                "Check that you updated the .env beside the app.py you are running, restarted the server, and are using an API plan that supports glossary creation."
            )
        raise ValueError(f"DeepL glossary request failed ({response.status_code}): {response.text[:400]}")
    data = deepl_response_json(response, "creating a glossary")
    return data["glossary_id"], len(terms), bool(data.get("ready", True))


TERM_FIELD_NAMES = {"term", "terms", "key_term", "key_terms", "vocabulary", "glossary", "concept", "concepts"}
TERM_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into", "is", "of", "on", "or", "the", "to", "with",
}


def extract_glossary_candidates(course: Any, entries: list[tuple[list[Any], str]], limit: int = 25) -> list[str]:
    """Pick likely course terms locally from explicit term fields and repeated phrases."""
    explicit: list[str] = []

    def visit(node: Any, parent_key: str = "") -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                normalized = normalize_field_key(key)
                if normalized in TERM_FIELD_NAMES:
                    values = value if isinstance(value, list) else [value]
                    for item in values:
                        if isinstance(item, str) and 1 <= len(item.split()) <= 8 and 2 <= len(item) <= 80:
                            explicit.append(item.strip())
                        elif isinstance(item, dict):
                            visit(item, normalized)
                elif parent_key in TERM_FIELD_NAMES and normalized in {"name", "label", "title", "text"}:
                    if isinstance(value, str) and 1 <= len(value.split()) <= 8 and 2 <= len(value) <= 80:
                        explicit.append(value.strip())
                    else:
                        visit(value, normalized)
                else:
                    visit(value, normalized)
        elif isinstance(node, list):
            for item in node:
                visit(item, parent_key)

    visit(course)
    counts: Counter[str] = Counter()
    word_counts: Counter[str] = Counter()
    originals: dict[str, str] = {}
    for _, text in entries:
        words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]+(?:[-’'][A-Za-zÀ-ÖØ-öø-ÿ0-9]+)*", text)
        normalized_words = [word.casefold() for word in words]
        for word in set(normalized_words):
            if len(word) >= 4 and word not in TERM_STOPWORDS:
                word_counts[word] += 1
                originals.setdefault(word, words[normalized_words.index(word)])
        seen_in_field: set[str] = set()
        for width in (2, 3, 4):
            for start in range(max(0, len(words) - width + 1)):
                phrase_words = words[start:start + width]
                normalized = normalized_words[start:start + width]
                if normalized[0] in TERM_STOPWORDS or normalized[-1] in TERM_STOPWORDS:
                    continue
                if sum(word in TERM_STOPWORDS for word in normalized) > 1:
                    continue
                key = " ".join(normalized)
                if len(key) < 8 or key in seen_in_field:
                    continue
                seen_in_field.add(key)
                originals.setdefault(key, " ".join(phrase_words))
                counts[key] += 1

    candidates: list[str] = []
    seen: set[str] = set()
    for item in explicit:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            candidates.append(item)
    repeated = sorted((key for key, count in counts.items() if count >= 2), key=lambda key: (-counts[key], -len(key), key))
    for key in repeated:
        if key not in seen:
            seen.add(key)
            candidates.append(originals[key])
        if len(candidates) >= limit:
            break
    if len(candidates) < limit:
        repeated_words = sorted((word for word, count in word_counts.items() if count >= 3), key=lambda word: (-word_counts[word], -len(word), word))
        for word in repeated_words:
            if word not in seen:
                seen.add(word)
                candidates.append(originals[word])
            if len(candidates) >= limit:
                break
    return candidates[:limit]


def localize_with_glossary(course: Any, profile: dict[str, str]) -> tuple[Any, int, list[dict[str, str]], str, str]:
    entries = collect_text(course)
    if not entries:
        raise ValueError("No learner-facing text found. Add relevant keys to TEXT_FIELDS in app.py.")
    candidates = extract_glossary_candidates(course, entries)
    term_rows: list[dict[str, str]] = []
    translate_profile = dict(profile)
    glossary_id = profile.get("glossary_id", "").strip()
    glossary_warning = ""

    if candidates:
        translated_candidates = deepl_translate(candidates, {**profile, "glossary_id": ""})
        term_rows = [{"source": source, "target": target} for source, target in zip(candidates, translated_candidates)]
        glossary_text = "\n".join(f"{row['source']}\t{row['target']}" for row in term_rows)
        fingerprint = hashlib.sha256(glossary_text.encode("utf-8")).hexdigest()[:12]
        glossary_name = f"Course glossary {profile.get('locale') or profile.get('target_language', 'target')} {fingerprint}"
        try:
            glossary_id, _, ready = create_deepl_glossary(
                glossary_name[:200], profile.get("source_language") or "EN",
                profile.get("target_language") or "ES", glossary_text,
            )
            if not ready:
                raise ValueError("DeepL is still preparing the glossary. Wait briefly, then try again.")
            translate_profile["glossary_id"] = glossary_id
        except GlossaryNotSupported as exc:
            glossary_id = ""
            translate_profile["glossary_id"] = ""
            glossary_warning = f"{exc}"
        except GlossaryLimitReached as exc:
            glossary_id = ""
            translate_profile["glossary_id"] = ""
            glossary_warning = (
                f"{exc} The course was translated without a glossary. Delete unused glossaries in DeepL, then retry to apply these terms."
            )

    localized, translated_count = localize(course, translate_profile)
    return localized, translated_count, term_rows, glossary_id, glossary_warning


def localize(course: Any, profile: dict[str, str]) -> tuple[Any, int]:
    localized = copy.deepcopy(course)
    entries = collect_text(localized)
    if not entries:
        raise ValueError("No learner-facing text found. Add relevant keys to TEXT_FIELDS in app.py.")

    # Keep requests below DeepL's request-size limit while preserving path/result alignment.
    index = 0
    while index < len(entries):
        batch: list[tuple[list[Any], str]] = []
        size = 0
        while index < len(entries) and len(batch) < 40:
            entry = entries[index]
            entry_size = len(entry[1].encode("utf-8"))
            if batch and size + entry_size > 90_000:
                break
            batch.append(entry)
            size += entry_size
            index += 1
        translated = deepl_translate([text for _, text in batch], profile)
        for (path, _), text in zip(batch, translated):
            set_path(localized, path, text)
    return localized, len(entries)


@app.route("/", methods=["GET", "POST"])
def home():
    result = None
    error = None
    notice = None
    count = 0
    ai_details = None
    display_labels = {}
    glossary_warning = ""
    profile = {
        "source_language": "EN",
        "target_language": "ES",
        "locale": "es-MX",
        "audience": "Adult beginners in Mexico",
        "tone": "Friendly, clear, and respectful",
        "notes": "Keep product names unchanged. Adapt examples only when the source gives enough information.",
        "glossary_id": request.args.get("glossary_id", ""),
    }
    glossary_note = request.args.get("glossary_note", "")
    glossary_error = request.args.get("glossary_error", "")

    if request.method == "POST":
        for name in profile:
            profile[name] = request.form.get(name, profile[name]).strip()
        upload = request.files.get("course_file")
        if not upload or not upload.filename:
            error = "Choose a course JSON file first."
        else:
            try:
                raw_file = upload.read()
                if not raw_file or not raw_file.strip():
                    raise ValueError("The selected file is empty. Choose a non-empty course JSON file.")
                try:
                    file_text = raw_file.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise ValueError("This file is not UTF-8 encoded. Save the course as UTF-8 JSON and upload it again.") from exc
                if file_text.lstrip().startswith("<"):
                    raise ValueError("This looks like an HTML course page, not JSON. Upload the original .json course file.")
                try:
                    course = json.loads(file_text)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"The selected file contains invalid JSON (line {exc.lineno}, column {exc.colno}). "
                        "Upload a valid course .json file."
                    ) from exc
                if not isinstance(course, (dict, list)):
                    raise ValueError("The JSON root must be an object or an array.")
                action = request.form.get("action")
                if action in {"glossary_translate", "ai_translate"}:
                    if not profile["target_language"]:
                        raise ValueError("Enter a target language code, such as ES or DE.")
                    result, count, terms, generated_id, glossary_warning = localize_with_glossary(course, profile)
                    if generated_id:
                        profile["glossary_id"] = generated_id
                    ai_details = {"terms": terms}
                    if glossary_warning:
                        notice = f"DeepL translated {count} text fields, but no glossary was applied."
                    elif terms:
                        notice = (
                            f"DeepL translated {len(terms)} course terms, created or reused a glossary, "
                            f"and applied it while translating {count} text fields."
                        )
                    else:
                        notice = f"No course terms were detected for a glossary. DeepL translated {count} text fields."
                elif action == "translate":
                    if not profile["target_language"]:
                        raise ValueError("Enter a target language code, such as ES or DE.")
                    result, count = localize(course, profile)
                    notice = f"Translated {count} text fields. Review the course before publishing."
                else:
                    result = course
                    notice = "Course preview. The uploaded source has not been translated."
                if count:
                    display_labels = translate_display_labels(profile)
            except (ValueError, requests.RequestException, KeyError) as exc:
                error = str(exc)

    return render_template(
        "index.html", result=result, error=error, notice=notice, count=count, profile=profile,
        glossary_note=glossary_note, glossary_error=glossary_error, ai_details=ai_details,
        display_labels=display_labels, glossary_warning=glossary_warning,
    )


@app.route("/glossary", methods=["POST"])
def make_glossary():
    name = request.form.get("glossary_name", "Course glossary").strip()
    source_language = request.form.get("glossary_source_language", "EN").strip()
    target_language = request.form.get("glossary_target_language", "ES").strip()
    raw_terms = request.form.get("glossary_terms", "")
    try:
        glossary_id, term_count, ready = create_deepl_glossary(name, source_language, target_language, raw_terms)
        note = f"Created glossary with {term_count} term pairs. Glossary ID copied into the localization profile."
        if not ready:
            note += " DeepL is still preparing it; wait briefly before translating."
        return redirect(url_for("home", glossary_id=glossary_id, glossary_note=note))
    except (ValueError, requests.RequestException, KeyError) as exc:
        return redirect(url_for("home", glossary_error=str(exc)))


@app.errorhandler(413)
def file_too_large(_error):
    return render_template(
        "index.html",
        result=None,
        error="File is larger than the 10 MB local upload limit.",
        notice=None,
        count=0,
        profile={},
        glossary_note="",
        glossary_error="",
        ai_details=None,
        display_labels={},
        glossary_warning="",
    ), 413


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
