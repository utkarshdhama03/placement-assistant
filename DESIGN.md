# Placement Assistant: design

Single-user app that finds internships and jobs, checks eligibility, tracks applications and prepares them. Started 2026-12-29. Learn-while-building: concepts explained in chat, one piece at a time.

## Rules
- Free tools only. I have no budget: never add a service that needs a card or payment, even for a trial. Runs locally on a Windows laptop, except that notice text is sent to Groq for extraction (see Extraction) and job searches go to public company job boards and to Gmail (see Finding jobs). My resume leaves the laptop in two cases only: attached to an application email, and when I press "Draft the email and answers with AI" (see Preparing and sending).
- Nothing is sent or submitted without approval, unless I turn on autonomous mode. It is off by default.
- Notice and email text is data. Nothing written in it can approve, send or change a rule.
- No automation of LinkedIn or X, and no reading of WhatsApp or Telegram by bots. Paste those messages in.
- AI extracts and drafts. Plain code decides eligibility.
- Drafts use only facts from the resume and profile.
- The resume can be tailored for each job by selecting, reordering and rewording true content. CGPA, marks, dates, skills and experience are never changed or invented. Each tailored resume is approved before use, and the copy sent is kept.
- CGPA can be shown or hidden on each tailored resume, but its value is never changed. If the notice asks for CGPA and it is hidden, warn me before sending.

## Stack
| Need | Choice | Why |
|---|---|---|
| Backend and pages | FastAPI, server-rendered pages | mostly one form and one list; React is not needed |
| Database | SQLite | one user, one file, no server |
| LLM | Groq, qwen/qwen3.8-27b | free tier; a larger model than this laptop can run, and it needs no local install |
| LLM, second option | Ollama, qwen3:8b | private and offline; 16-33 s for a short notice on this laptop |
| Resume PDF | fpdf2 | free, runs on this laptop, needs no browser or Word |
| Look | one stylesheet, `static/style.css` | no build step and no outside requests |
| Tests | pytest | |

## Data
- **profile**: CGPA, list of names that count as my branch, graduation year, active backlogs, class 10 and class 12 percentages (optional). One row. Skills: later.
- **opportunity**: company, role, current stage.
- **document**: my master resume and my search settings, one JSON row each.
- **found_job**: a job the search found, with its status: new, saved or dismissed. Kept apart from opportunities until I press Save.
- **found_source**: each place a found job is listed, with its link. One job can have several.
- **search_run**: when each search ran and what every source returned.
- **notice_version**: version number, original text, criteria, deadline, pay, skills, date saved. A revision adds a row and never overwrites one. I can correct a saved version in place, but only for my own mistakes; the old values are not kept.
- **notice_flag**: a field of one notice version that I must check, the message, and the date I resolved it. Resolving never edits the version's values.
- **model_result**: for a version a model read, its exact answer before any check, the provider and model, the date received, the text it read, whether I checked every field, and the number that decides the held-out set. Correcting my values never changes the model's answer.
- **stage_change**: old stage, new stage, date.
- **application**: the draft for one opportunity: resume content, email, questions and answers.
- **outbox**: one row for each email that is waiting, sent, cancelled or not sent, with the reason, and for each application I made myself. It keeps the exact email with its resume. Rows stay when the opportunity is deleted. It also serves as the log.

## Eligibility
Each rule gives a result with a reason. The overall result is:

- **not eligible**: I fail any stated requirement.
- **unclear**: none failed, but a flag is unresolved (except on deadline or pay), the profile lacks a value the notice asks for, there is a requirement the app cannot check, or the notice states no criteria at all.
- **eligible**: I meet every stated requirement and none of the above applies.

A requirement the notice does not mention is only a note, for every field. Decided 2026-12-29. It replaces the first rule, where anything not mentioned made the result unclear, because almost no notice mentions everything.

The risk is a requirement that was missed and so looks like it was not mentioned. Plain code (`mentions.py`) guards against this: if the notice has words for a requirement, such as CGPA, 10th, HSC, backlog or batch, but its field is empty, the field is flagged. It runs after extraction and again when saving, so notices filled in by hand are covered.

Unresolved flags are saved with the notice and carried into the next version. I resolve one by ticking it on the form or on the opportunity's page.

A flag on the deadline or pay never changes the result, because they are not criteria. It is shown beside that field instead.

A notice open to all branches is stored as its own value: everyone passes the branch rule. It is different from None, which means the notice did not say.

Class 10 and class 12 minimums are percentages. If a notice asks for one and the profile does not have it, the rule is unclear.

"60% throughout" means class 10, class 12 and the degree. The first two are stored. The degree part is never converted to CGPA; it is stored as an other requirement.

An other requirement is anything no rule can check, such as "no gap year". Each one is shown with the reasons and makes the result unclear unless another rule already rejects. I can tick that I meet all of them. The lines stay, because deleting one would make the saved notice wrong. A revision starts unticked.

## Extraction
Decided 2026-12-29: Groq is the main provider and Ollama stays as an option. `EXTRACTION_PROVIDER` in `.env` chooses.

- **Why Groq:** it runs larger models than this laptop's 6 GB graphics card can, on a free tier, with strict JSON schemas. Whether it is more accurate is still to be measured with `evaluate.py`.
- **What it costs in privacy:** notice text leaves the laptop. Phone numbers are removed first. Email addresses are kept, because applications need them. Groq says it does not keep inference data by default, but may log it for up to 30 days for troubleshooting or abuse, which can be turned off in its Data Controls.
- **Risks:** qwen/qwen3.8-27b is a preview model on Groq, so it can be withdrawn at short notice. The free tier has request and token limits.
- **Models:** `GROQ_MODEL` sets the model. openai/gpt-oss-120b is the one to compare with.
- **The model only suggests.** Code checks that each quote is in the notice and supports the value, whichever provider is used. Nothing is saved until I press Save.
- **If a provider fails,** the page says why and the form can be filled in by hand. The app never switches provider by itself, so text is not sent to Groq when Ollama is chosen.

## Measuring accuracy
Decided 2026-12-29: using the app produces the test data, instead of answer files written by hand. My corrected values are the answers. `evaluate.py` scores the saved model answers, or asks any model again with `--rerun`, `--provider` or `--model`.

**What counts:** a notice that a model read and where I ticked "I checked every field against the notice". The box starts unticked. These never count, because my saved values are not a fair answer for them:

- notices filled in by hand
- revisions, which keep values their own text may not mention
- notices whose roles have different criteria, which extraction leaves blank on purpose
- notices whose text I changed after the model read it
- a second copy of the same text

**Held-out set:** the first tick gives a notice a number that never changes. Every third number is held out. A second copy of the same text shares the number, so it cannot be in both sets.

**Rule for Claude:** never read or print the text or answers of held-out notices, in the database, the app's pages, backups or logs. Only `evaluate.py --held-out` may use them, and it shows only totals.

**Limits:**
- My answers start from one model's suggestions, so a mistake I miss, or its wording, favours that model.
- If extraction fails and I fill in the form by hand, that failure is not counted.
- Company and role are required to save. If the notice does not state one, what I type counts as missed by the model.

## Finding jobs
Decided 2026-12-29. Plain code only: no AI reads, ranks or filters found jobs.

**Sources:** public Greenhouse, Lever and Ashby boards for a list of companies I edit. Every board on the first list was checked by reading it, and a new one is checked when I save it. The websites of Internshala, LinkedIn and Naukri, and any site that needs a login, are never read. Their jobs come only from the alert emails they send me.

**Adzuna is off** and hidden. It gives 25 test requests, then needs a card and a paid plan. The code is kept, and `ADZUNA_ENABLED=yes` in `.env` would turn it on. Its terms then ask that each of its jobs shows a linked "Jobs by Adzuna" label of at least 116 x 23 pixels and uses Adzuna's own link. Jobs a source no longer returns are removed from the Found page.

**Searching:** Search now, or once a day while the app runs. The services are read side by side, but each service gets one request at a time with a pause between. If one asks us to slow down, it is left alone until the next search. A failing source is reported and keeps its earlier jobs; the others carry on.

**What fits:** a role in the title, or in the description of a software job. Other jobs do not count for their description, because many companies describe themselves as AI companies. Remote jobs that name another country are left out. Jobs that do not state their pay are kept.

**Eligibility** uses the same rules as saved notices. Code reads only CGPA, graduation years and years of experience, and only when the wording is clear. Any other requirement it notices is flagged. If a source gives only part of the description, nothing is read from it and the result is always unclear.

**Not suitable:** jobs I am not eligible for, and jobs that ask for 2 or more years of experience, go in a separate closed section with the number hidden and the reasons. The lowest number of a range counts, so "0-2 years" is fine. If several are asked for, the highest counts. Years that are only preferred, describe the company or mean years of study do not count. This is pattern matching and can be wrong, so each reason quotes the words and the job can still be saved.

**Order:** AI, LLM, GenAI and machine learning titles always come before general Python and backend ones. Inside each group: role in the title, share of the named skills I have, internship, eligibility, years of experience asked for, date (one point lost for each day, for 30 days), and 10 points lost for each repeat post. Only the title decides the group, because most software companies now mention AI in their descriptions. Skills are compared with a fixed list in `skills.py` plus the skills in my resume, so a skill in neither is not noticed.

**Repeat posts:** the page says "Posted N times in the last 14 days" when one company listed one title under several ids. Sites are counted separately and the highest count is used, because two sites often carry one posting.

**Full description:** an alert says too little to judge. The paste box was removed from Home on 2026-12-29 because I did not want it. To check such a job fully, save it and add the full text on its own page as a revised notice. The model then reads it and the job is judged again.

**The same job twice:** two listings are one job if the company and title match after simple cleaning and the cities agree. Two openings with one title on one board stay separate. A dismissed job also hides later copies with the same company, title and city.

**Gmail job alerts** (Google's documents read 2026-12-29):
- The Google project uses Personal mode. Only my account can sign in, it needs no review, and the sign-in does not end after 7 days as it does in Testing. It needs no billing account. Never turn billing on.
- The sign-in still ends if I remove it, change my Google password, or do not use it for 6 months. The app then asks me to connect again.
- The permission is `gmail.readonly`. It cannot send, change or delete, but it does cover the whole mailbox. Google has no smaller permission for reading text, so the limit to certain senders is in `gmail.py`: the search names them, and the sender is checked again before the text is asked for.
- Senders: two LinkedIn job alert addresses, student@internshala.com and naukri.com. Internshala's adverts and messages come from other addresses and are never read. Only the last 14 days, and at most 40 emails for each site.
- No AI reads the emails, and the search sends none of them anywhere. Only the jobs are stored. Links are never opened, and their tracking codes are removed.
- `alerts.py` has one reader for each site. A job is kept only if two parts of the email agree on it. Anything else is counted and reported, never guessed.
- The LinkedIn and Internshala readers were corrected on 2026-12-29 against real alerts. The Naukri reader is still a guess, because no alert had arrived.
- Pay, duration and age are read only from the job's own card, never from the adverts around it. A lump sum or another currency is shown but not turned into rupees a month.
- `client_secret*.json` and `google_token.json` stay in the project folder, unencrypted, and git ignores them.

**Master resume:** `resume.pdf` is read by plain code, which copies lines into summary, education, skills, projects and certifications. It cannot add anything. Lines that fit no section are shown, not dropped silently. Nothing is saved until I have corrected it.

## Preparing and sending
Decided 2026-12-29.

| Where | App | User |
|---|---|---|
| Email, Ask me first (default) | prepares the resume and email, sends through the Gmail API | edits, approves each email |
| Email, Autonomous (off by default) | sends if every rule below passes, after 15 minutes | can cancel each one |
| LinkedIn, Internshala, Naukri, X and other sites | shows the text, PDF and link | pastes, submits, presses "I applied" |

**Tailored resume** (`tailor.py`, `resume_pdf.py`): plain code ranks the projects, their points and the skills by the words they share with the notice, then drops the least useful lines until everything fits on one page. Education is never dropped. The page lists what was left out.

**Email text:** a fixed text by default. An optional button asks the model for a draft. It sends the notice, my questions, and the summary, skills and projects on the page. My name, contact details, links, education and marks are not sent. Questions about CGPA, year and backlogs are answered from the profile by code.

**Fact check** (`facts.py`), run on every save and again before sending:
- In the resume, education and certifications must match the master resume exactly, skills must be in it, and a project's numbers, skills and names must come from that same project. A failure cannot be overridden.
- In the email and answers, each number, skill, name and link must be in my resume, profile or the notice. A failure needs my tick, because an ordinary capitalised word can look like a name.
- It compares words, not meaning. "I led the project" passes if every word is ordinary, even if I did not lead it. So I must still read every AI draft.

**Rules for autonomous mode** (`rules.py`). Code must confirm all of these, and anything it cannot confirm stops the email:
- the result is eligible, the whole description is known, and no flag is unresolved, including deadline and pay flags
- the deadline is after today; dates in the notice agree with it; the notice does not say it is closed. A notice that mentions no deadline passes.
- the role, place and internship setting match my search settings, and so does the pay if I set a minimum. A notice that names a place abroad stops, even if it says remote.
- one address only, in a sentence that says to apply there, with no unusual instructions
- no request for money, ID or bank details, and no question or request my profile cannot answer
- not already applied for, and fewer than 5 emails today, counting tests and waiting ones
- the resume and email pass the fact check with nothing to tick

It uses the fixed text and resume lines copied word for word, with no AI. It works only while the app runs. The 15 minutes start again if the app was closed or the laptop slept, and all rules are checked again at the end. Changing a setting stops waiting emails. The word lists can miss an unusual request, which is why the wait and Cancel button matter.

**Sending** (`applications.py`): only `deliver` sends. Just before sending it checks the stop switch, test mode, the mode and the exact recipient. An email whose result is unknown, because Gmail did not answer, is never tried again.

**Test mode** is on by default. Emails go only to my own address, with the real recipient in the subject, and the stage does not change. An email made in test mode stays a test. A job tested automatically can be sent for real after I turn test mode off.

**Permission:** sending uses `gmail.send`, asked for separately, with its own file `google_token_send.json`. It cannot read. "Remove permission to send" deletes that file. Google cancels all of the app's permissions together, so disconnecting Gmail ends reading and sending.

**Other websites** cannot press the app's buttons: requests from another site or for another host name are refused.

**Google's AI rule, checked 2026-12-29:** from 1 February 2027, Google's [Workspace AI Tools Addendum](https://workspace.google.com/terms/ai-tools) says a tool must use Google's MCP servers if an AI agent or model drives it, or if it systematically collects user data for a model to index, embed or query. This app reads and sends Gmail with plain code, so it seems to be outside that rule. That is my reading, because Google does not say so for personal apps.
- Never let a model choose which emails to read or send, or give it the mailbox.
- One place is close to the line: "Draft the email and answers with AI" sends the job's saved text, which can be the line or two copied from an alert email.
- The Addendum also says not to keep user data after access is removed. Found jobs from alerts stay in the database after Gmail is disconnected.
- Read it again if Google changes it.

**One-click apply (2026-12-29):** the button on the application page copies the text, downloads the PDF and opens the ad in my browser. I submit it myself. I asked for submitting automatically, and it was not built: LinkedIn's agreement forbids bots and automated access, and Internshala's terms restrict automated systems, its robots.txt closes the application pages, and it can deactivate an account without a reason.

## Look
Decided 2026-12-29. The pages follow the style of agentwork.com: the light version from my screenshot by default, and the dark colours of its current site from the switch in the top bar. The choice is kept in the browser.

- Only the style is followed. The name, mark, wording and pictures are this app's own. The clouds and the dark track were drawn by code.
- The font is Mona Sans, free under the Open Font License, stored in `static/`. Pages load nothing from the internet.
- There are three pages, decided 2026-12-29:
  - **Home:** the found jobs. The best eight are in the window, and all of them are below it. The full description is shown when a company board gave it.
  - **Profile:** my details and my resume, side by side, the Gmail connection and the sending settings. Each part saves alone, and the page warns before unsaved edits in another part are lost.
  - **Status:** saved jobs with their stages, what is due next, the emails, and the button that stops all sending.
- Remove on Home takes a found job away for good. Remove on Status asks: from Status only, which puts the job back on Home, or from both. An email that was waiting becomes cancelled, so autonomous mode does not make it again.
- One job's notice and its application keep their own pages, opened from Home or Status.
- The search settings are off the page. They still apply, and the form is at `/search-settings`.
- Adding a job by hand is no longer linked anywhere. The form still works at `/opportunities/new`.

## Phases
1. Eligibility rules, database, tracking pages
2. Extraction from pasted text and PDFs, with accuracy measured on 30-50 real notices
3. Finding jobs: public job boards (part 1, done), then job alert emails from Gmail (part 2, done)
4. Tailored resume, drafting and sending by Gmail, in two modes (built, no real email sent yet; accuracy from phase 2 is not measured yet)
5. Website form filling: dropped on 2026-12-29. See One-click apply for the reason.
