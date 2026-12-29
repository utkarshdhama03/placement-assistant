# Placement Assistant

A web app that runs on your own laptop. It finds internships, checks each one against your profile, and prepares a resume and email for the ones you choose. You decide what is sent.

I built it for my own campus placement season, using only free tools.

![Home page with the best matching jobs](docs/home.png)

*The screenshots use made-up jobs and a made-up person.*

## What it does

- **Finds jobs** from public Greenhouse, Lever and Ashby job boards, and from the job alert emails that LinkedIn, Internshala and Naukri send to your Gmail.
- **Checks that you fit.** Plain Python rules compare the notice with your CGPA, branch, graduation year, backlogs, and class 10 and 12 marks. The answer is eligible, not eligible or unclear, always with the reasons.
- **Reads notices.** An AI model picks out details such as the CGPA and deadline, and code checks that each quote is really in the notice.
- **Prepares applications.** It chooses the most relevant lines of your resume, makes a one-page PDF and writes a short email. Facts that are not in your resume, your profile or the notice are refused or marked for you to check.
- **Tracks everything**, from Saved to Offer.

![Status page with saved jobs](docs/status.png)

## How it decides

- **AI never decides whether you are eligible.** It only suggests values from the text. The rules are ordinary code with tests.
- **"Not mentioned" is not the same as zero.** If a notice does not mention a rule, that is shown as a note and never counts against you.
- **Doubt is shown.** If a notice uses words like "backlog" but no value was read, the field is marked for you to check.
- **Nothing is sent by default without your approval.** Test mode is on at first, so emails go only to you.
- **No website bots.** For jobs on LinkedIn, Internshala and similar sites, the app copies your text, downloads the PDF and opens the ad. You submit it yourself.

[DESIGN.md](DESIGN.md) explains every decision and its reasons.

## Built with

Python, FastAPI, Jinja2, SQLite, pypdf, fpdf2 and pytest. The model runs on Groq's free tier, or on your laptop with Ollama. The pages use plain HTML, CSS and a little JavaScript, with no build step.

## Run it

You need Windows and Python 3.13. Other versions and systems have not been tried.

```powershell
git clone https://github.com/utkarshdhama03/placement-assistant.git
cd placement-assistant
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python.exe app.py
```

Open http://127.0.0.1:8000. Then:

1. On **Profile**, fill in your details.
2. Put your resume in the project folder as `resume.pdf`, press **Import resume.pdf**, check the result and save it.
3. On **Home**, press **Search now**.

Searching the company job boards needs no key and no account. The roles, places and companies to search are at http://127.0.0.1:8000/search-settings.

### Optional: reading notices with AI

Get a free key from https://console.groq.com/keys and put it in `.env` as `GROQ_API_KEY`. To keep all text on your laptop instead, install [Ollama](https://ollama.com), run `ollama pull qwen3:8b`, and set `EXTRACTION_PROVIDER=ollama`.

To add a notice, such as one from your college, open http://127.0.0.1:8000/opportunities/new.

### Optional: job alerts from Gmail

1. In the [Google Cloud console](https://console.cloud.google.com), create a project and turn on the Gmail API. You do not need billing.
2. Create an OAuth client of type **Desktop app** and download its JSON file.
3. Put the file in the project folder. Its name must start with `client_secret`.
4. On **Profile**, press **Connect Gmail**.

Google's permission covers reading the whole mailbox. The app asks only for emails from the job alert senders listed in `gmail.py`. Sending needs a second, separate permission.

## Your data

Your profile, resume, saved jobs and sign-in files stay in the project folder, and `.gitignore` keeps them out of git. The database and sign-in files are not encrypted.

Two things can leave the laptop:

- **To Groq, if you use it:** notice text, with phone numbers removed. If you press **Draft the email and answers with AI**, your resume's summary, skills and projects are sent as well, but not your name, contact details or marks.
- **Through Gmail:** the emails you approve, or that autonomous mode sends if you turn it on.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest
```

There are more than 800 tests. They use made-up data and need no key or internet.

`evaluate.py` measures how well a model reads notices, using the ones you have checked in the app.

## Known limits

- Sending through Gmail is tested only with a stand-in for Google. No real email has been sent yet.
- Accuracy on real notices has not been measured yet.
- LinkedIn and Internshala alerts hold only a line or two about each job, so most of those stay unclear until you read the full post.
- The reader for Naukri alerts has never seen a real one.
- It is made for one person on one laptop. There is no login, so do not put it on a public server.

## Credits

The font is [Mona Sans](https://github.com/github/mona-sans), under the [Open Font License](static/MonaSans-OFL.txt). The look is inspired by [agentwork.com](https://agentwork.com). This project has no connection with Agentwork or with any job site named here.

## Licence

The code is under the [MIT licence](LICENSE). The font has its own licence, linked above.
