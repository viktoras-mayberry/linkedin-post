# LinkedIn autoposter

A small always-on service that writes a LinkedIn post and publishes it to your personal profile at set times each day, with a stock
photo or short video from Pexels attached. Nothing is reviewed before it goes out.

## How it works

- `app/scheduler.py` checks once a minute whether a posting time has passed. A slot that
  was missed while the service was down is still posted for up to three hours afterwards,
  and a slot is never posted twice.
- `app/writer.py` picks a topic and an angle that have not been used recently and asks
  Claude for the post. `profile.md` is the only source of facts about you that the model
  is given, so add your headline, roles, projects and the voice you want to it.
- `app/papers.py` picks the most upvoted paper from Hugging Face's Daily Papers feed that
  has not been posted about yet. The first post of the day is about that paper, every
  `PAPER_EVERY_DAYS` days. The writer is given the title, authors and abstract only, and
  the post links to the paper on arXiv. If the feed is down, that post is a general one.
- `app/media.py` searches Pexels with a phrase the writer supplies, taking turns between
  a photo and a short video and never reusing one. The post ends with the credit line
  Pexels asks for ("Photo by ... on Pexels"). If no media can be found or uploaded, the
  post goes out as text only and the status page says why.
- `app/linkedin.py` handles the LinkedIn login, image and video upload, and the Posts API.
- `app/main.py` serves a status page with the login button, a preview and a
  publish-now button, protected by `ADMIN_KEY`.
- The login and the post history are kept in `DATA_DIR/state.json`.

## Settings

Copy `.env.example` to `.env` and fill it in. `TIMEZONE` has no default; the service
refuses to start without it.

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\uvicorn app.main:create_app --factory --port 8000
```

Open `http://localhost:8000/?key=<ADMIN_KEY>`, click **Log in with LinkedIn**, then
**Preview a post** to see what the writer produces without publishing anything.

Set `POSTING_ENABLED=false` while testing if you do not want scheduled posts going out.

## LinkedIn developer app

1. Go to <https://www.linkedin.com/developers/apps> and create an app. LinkedIn requires
   the app to be linked to a LinkedIn Page; a free Page you create yourself is enough.
2. On the **Products** tab, add **Share on LinkedIn** and **Sign In with LinkedIn using
   OpenID Connect**.
3. On the **Auth** tab, copy the Client ID and Client Secret into your settings, and add
   `<PUBLIC_BASE_URL>/auth/callback` under redirect URLs, once for local use
   (`http://localhost:8000/auth/callback`) and once for the deployed URL.

## Deploy on Railway

1. Create a project from the GitHub repo. Railway builds the `Dockerfile`.
2. Add a volume mounted at `/data` and set `DATA_DIR=/data`.
3. Set the variables from `.env.example` in the Variables tab. `PUBLIC_BASE_URL` is the
   public domain Railway gives the service.
4. Keep the service at one replica. The scheduler runs inside the web process.
5. Open `<PUBLIC_BASE_URL>/?key=<ADMIN_KEY>` and log in with LinkedIn.

## Things to know

- A LinkedIn login lasts 60 days and cannot be renewed automatically for a standard app.
  The status page shows the days left; log in again before it runs out.
- LinkedIn retires API versions after about a year. When posts start failing with a
  version error, move `LINKEDIN_API_VERSION` forward.
- Your Bedrock key needs access to Claude Opus 5.5 in `AWS_REGION`.
- Pexels allows 200 requests an hour and 20,000 a month on a free key; this service uses
  one or two per post.
- Videos are limited to clips of 5 to 60 seconds at up to 720p, and 60 MB.
- The admin key travels in the URL, so treat links to the status page as passwords.
