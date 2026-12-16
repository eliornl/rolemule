# RoleMule — User Guide

- [Getting started](#getting-started) · [Profile setup](#profile-setup) ·
  [Dashboard](#dashboard) · [Creating applications](#creating-applications) ·
  [Chrome extension](#chrome-extension) · [Interview prep](#interview-prep) ·
  [Mock session](#mock-session) · [Hiring outreach](#hiring-outreach) ·
  [CV optimization](#cv-optimization) · [Career tools](#career-tools) ·
  [Settings](#settings) · [CLI](#cli) · [FAQ](#faq)

## Getting started

1. Open the app (http://localhost:8000 for a local install) and click **Try Free**.
2. Enter your full name, email, and password, then **Create Account**. Accounts
   work immediately — no email verification. Several people sharing one
   machine each create their own account the same way.
3. Complete profile setup (below), then add an AI provider key in
   **Settings → AI Setup**.

**Password:** at least 8 characters with an uppercase letter, a lowercase
letter, a number, and a special character.

**Sign-in lockout:** 5 failed attempts lock the account for 15 minutes.

**Forgotten password:** there is no email reset. The instance operator
resets it on the host: `python scripts/reset_password.py you@example.com`
(`docker exec -it rolemule …` in Docker).

## Profile setup

Your profile drives every AI output. The wizard has 5 steps; the fastest
start is uploading your resume (PDF, DOCX, or TXT, up to 10 MB) in the
Quick Start before step 1 — the app extracts and pre-fills the fields for
you to review. Or click "Fill in manually."

1. **Basic information** — city/region/country, professional title, years of
   experience (0 is valid), professional summary; "currently a student" optional.
2. **Work experience** — company, title, dates, achievements per role. If you
   have no relevant experience yet, check *"I don't have any relevant work
   experience yet"* instead of adding a placeholder job.
3. **Education** — institution, degree, field, dates. No formal education?
   Check *"I don't have formal education to add"*.
4. **Skills** — type and press Enter; aim for 5–10 relevant skills.
5. **Career preferences** — salary range (optional), job types, company
   sizes, work arrangement, max travel, and **work authorization** — set
   this accurately: the extension uses it (and visa sponsorship) to answer
   employer screening questions before any AI guess.

Click **Complete Setup** to finish.

## Dashboard

Statistics cards summarize your funnel: total applications, applied
(includes Interview/Offer/Rejected stages), interviews, and response rate
((Interview + Offer + Rejected) ÷ all tracked). Analysis-only cards with no
tracking stage are excluded from the response rate.

**Filter bar:** search (title/company), date range, status
(Applied/Interview/Offer/Rejected), sort (newest, oldest, recently updated,
company A–Z, title A–Z).

**Cards:** job title, AI badge (`Analyzing`, `✓ Ready`, `Failed`), company
(**Unknown** when the posting omits the employer), date, match score.
Stage buttons appear once analysis completes: click to set
Applied/Interview/Offer/Rejected, click again to undo. The trash icon
deletes (with confirmation). A pulsing dot on "← Back to Dashboard" means
an analysis finished while you were elsewhere.

**Duplicate jobs** are not added twice — you'll see a notice if the same
role/employer already exists.

## Creating applications

Click **New Application** and either paste the job description or upload a
file (PDF, TXT, or DOCX, up to 5 MB). The AI extracts company, title, and
requirements; you never type them by hand.

Five agents run in parallel branches (~30 seconds): Job Analyzer →
Profile Matcher + Company Research in parallel → **gate check** (below
the 50% default threshold, or on a weak recommendation, it asks whether
to continue) → Resume Advisor + Cover Letter Writer in parallel. If you
turned off **Auto-generate documents** in Settings, the Cover Letter and
Resume tabs each show their own generate button instead — click it to
run that step on demand.

The detail page has 10 tabs: **Company**, **Your Fit** (score, strengths,
gaps), **Strategy**, **Job Details**, **Cover Letter** (Copy button),
**Resume** (Overview / Experience / Keywords & ATS / Summary), **Interview**,
**Optimize CV**, **Mock Session**, **Outreach**. Cover Letter, Resume, and
Interview tabs have **Regenerate** (5/hour). When a posting URL was saved,
the header shows a **View posting** link.

## Chrome extension

Two actions from the toolbar, on any job site or company careers page:

- **Analyze This Job** — sends the visible posting to your dashboard for
  the full workflow.
- **Match Form To Profile** — fills a visible application form from your
  profile (AI mapping merged with deterministic rules for name, contact,
  work authorization, visa sponsorship, country, education, and common
  screening questions; also attaches your uploaded resume to file fields
  when present). Main page only — nested iframes aren't scanned. Always
  review before submitting; the popup reports how many fields filled/failed.

Requires login and a completed profile. Install: `chrome://extensions` →
Developer mode → **Load unpacked** → select `extension/`. If extraction
fails, open the posting's detail page first, or highlight the description
and click Analyze — the selection override is the most reliable path.
Full details and troubleshooting: [extension/README.md](extension/README.md).

## Interview prep

On the **Interview** tab of a completed application: **Generate Interview
Prep**, wait for generation, then browse three sub-tabs — **Process**
(rounds, timeline, format), **Questions** (behavioral with STAR frameworks
from your profile, technical, company-specific, questions to ask them),
**Preparation** (elevator pitch, selling points, salary discussion,
addressing concerns, logistics, day-before checklist). Regenerate: 5/hour.

## Mock session

On the **Mock Session** tab of a completed application: pick a style
(**HR**, **Pro**, **Manager**) and length (**10/15/20 min**), then
**Start mock session**. Answer by typing (Enter sends, Shift+Enter for a
new line) or voice (browser speech; the mic pauses while the interviewer
speaks, and typed answers always work as fallback). **More** holds
**End early** (waits for any in-flight answer, then scores) and **Abort**
(no score). When time runs out or you end early — including any unsent
draft — you get a debrief: overall summary, scored dimensions, strengths/
improvements, and a stronger sample answer per turn. Grounded in this
application's analysis, company research, and your profile; uses your own
API key. No audio is uploaded to RoleMule.

## Hiring outreach

On the **Outreach** tab of a completed application: **Find contacts & draft
messages** searches public web sources only (company sites, news, team
pages — not professional networking profile sites) for likely hiring
contacts and drafts personalized email/short-message copies. Copy and send
them yourself — RoleMule never sends. If no credible contacts are found
you still get generic drafts. Regenerate replaces the result. Rate limit:
5/hour.

## CV optimization

On the **Optimize CV** tab of a completed application: choose **Max
Iterations** (2–7, default 5) and **Stop at score** (7.0–9.5, default
8.5), then **Start Optimization**. An AI hiring manager scores your CV
against the job; an AI applicant revises it; the loop repeats until the
score threshold or iteration cap, updating live. You then get the
**Optimized CV**, **Cover Letter**, **Gap Analysis**, and **Iteration
History**. If quota stops the loop early, the best CV so far is saved.

Requires a completed workflow (finish it from the Cover Letter/Resume tab
if document generation was skipped). **Copy** any output, **Re-run** to
start over, or **Download CV**: server-side conversion to `.odt`
(LibreOffice when installed on the server, otherwise the built-in exporter;
`.docx` as last-resort fallback). Rate limits: 10 runs/hour, 10
downloads/hour. From the Resume tab, **Generate Resume Tips** runs the
Resume Advisor on demand; failures show a toast, never raw error JSON.

## Career tools

Six standalone tools at **Dashboard → Career Tools** — no application needed:

| Tool | Input → Output |
|------|----------------|
| Follow-up Email | Stage (application → phone screen → interview → final round → no response → rejection → offer) → subject, body, timing advice |
| Thank You Note | Interviewer, interview type, company/title, discussion points → ready-to-send email |
| Salary Coach | Offer, experience, target range → market assessment, negotiation script, pushback responses, email template |
| Rejection Analyzer | Rejection email, stage reached → likely reasons, improvements, follow-up template |
| Reference Request | Reference contact/relationship, shared company → request email, talking points, timeline |
| Job Comparison | 2–3 job descriptions, your priorities → scores by category, pros/cons, recommendation |

Rate limit: Salary Coach 5/hour; all other tools 10/hour.

## Settings

Five tabs. Preferences auto-save (no Save button):

- **Profile** — basic info, experience, skills, career preferences.
- **AI Setup** — pick a provider (Gemini, OpenAI, Anthropic, DeepSeek, Z.ai,
  Meta, Moonshot, Hugging Face, or local Ollama — no key needed), paste your
  BYOK key, optionally pick a model. Keys are encrypted at rest and never
  exposed. Switching provider clears the saved model.
- **Preferences** — minimum match threshold (default 50%), auto-generate
  documents on/off, cover-letter tone, resume advice style.
- **Privacy** — export your data (JSON); help page / onboarding tour.
- **Account** — change password, clear all applications, delete account.

## CLI

The `rolemule` CLI talks to the same API. `make setup`
installs it into the project venv (`venv/bin/rolemule`, or activate the venv).

```bash
rolemule doctor                  # verify connectivity (server must be running)
rolemule auth login              # or: rolemule auth token set
rolemule profile status
rolemule --format json workflow analyze posting.txt --wait
rolemule apps list
rolemule auth token create --name "CI" --save   # token for automation
```

Config lives in `~/.rolemule/` (`config.toml`, `credentials.json`). Global
flags (`--base-url`, `--format`) go **before** the subcommand; destructive
commands need `--confirm`. Every command:
[docs/cli-reference.md](docs/cli-reference.md).

## FAQ

**How accurate is the match score?** It's a signal, not a verdict: the
Profile Matcher scores qualifications (skills, experience, education)
against the posting's required (more) and preferred (less) criteria, plus
preferences (salary, work arrangement, company size, location). >75%
means most stated requirements are met; 50–75% means addressable gaps
(see the Strategy tab); below your threshold (default 50%) or on a weak
recommendation it triggers the gate check, but you can always continue
anyway. A complete profile makes the score more reliable. The threshold
is configurable in Settings → Preferences.

**Why does analysis take ~30 seconds?** Five agents in parallel
branches — Profile Matcher + Company Research together, then Resume
Advisor + Cover Letter Writer together after the gate — each calling
your chosen provider.

**Do I need my own API key?** Yes for cloud providers (Settings → AI
Setup); Ollama needs none. Keys are encrypted at rest with Fernet and
never logged or returned by the API. Get keys: [Google AI Studio](https://aistudio.google.com/app/apikey) ·
[OpenAI](https://platform.openai.com/api-keys) ·
[Anthropic](https://console.anthropic.com/settings/keys); for DeepSeek,
Z.ai, Meta, Moonshot, or Hugging Face, use the **Get API Key** link in
Settings → AI Setup after selecting that provider. Usage is billed to
your provider account.

**What files can I upload?** Resumes: PDF/DOCX/TXT up to 10 MB. Job
postings: PDF/TXT/DOCX up to 5 MB.

**Something's broken — how do I report it?** Open an issue at
<https://github.com/eliornl/rolemule/issues> with steps to reproduce,
expected vs. actual behavior, and your setup (Docker or local, browser if UI).
