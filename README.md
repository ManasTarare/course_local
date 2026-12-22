# Course Localizer

A local Flask app for previewing a course JSON file as a readable HTML page or translating it with DeepL. The combined localization action uses DeepL's text translation endpoint and glossary endpoints with one DeepL API key.

## Run on Windows

Open PowerShell in this folder:

```powershell
py -m venv env
.\env\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

Put your DeepL API key in `.env` as `DEEPL_AUTH_KEY`, then start the app:

```powershell
.\env\Scripts\python.exe app.py
```

Open http://127.0.0.1:5000. **Preview course** stays local. **DeepL glossary + translate** finds likely course terms locally, translates those candidate terms with DeepL, creates or reuses a glossary for that exact term set and language pair, then translates the course with the glossary.

## What the glossary does

The app looks for explicit term/concept fields and repeated short phrases in learner-facing text. This local extraction is a heuristic, not an AI understanding step; review the displayed term pairs. DeepL translates the candidates and its Glossary API stores them. The translation request then includes the glossary ID so those preferred terms are applied consistently.

Glossaries are reused when the same course terms and language pair are processed again. DeepL's API v2 glossary entries are not edited in place by this app; a changed term set gets a separate glossary. If the account reaches its glossary limit, remove unused glossaries in your DeepL account before retrying.

DeepL can translate idioms, but this workflow does not choose culturally equivalent sayings or rewrite examples for a particular audience. Review idioms and cultural references before publishing.

## Course content and downloads

The app preserves the JSON structure and translates learner-facing fields, including titles, descriptions, lessons, prerequisites, prompts, rubric criteria, questions, captions, and alt text. It renders the result as a course page and offers a standalone HTML download. JSON image paths remain references; the app does not inspect image pixels or translate text embedded inside image files.

## API key and privacy

Keep the API key in `.env`; do not commit that file. Preview only reads the uploaded JSON locally. Translation sends selected text to DeepL. The development server binds to `127.0.0.1` for local use.
