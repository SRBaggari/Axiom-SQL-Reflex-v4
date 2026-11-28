# Deploying for free on Hugging Face Spaces

The web app runs on Hugging Face's free **CPU basic** hardware (2 vCPU,
16 GB RAM, $0). The Space contains only two files; it clones this GitHub
repository when it builds.

## 1. Create the Space

1. Sign in at https://huggingface.co (a free account is enough).
2. Open https://huggingface.co/new-space and fill in:
   - **Space name**: e.g. `axiom-sql-reflex`
   - **License**: MIT
   - **SDK**: **Docker**, template **Blank**
   - **Hardware**: **CPU basic · free**
   - **Visibility**: Public (or Private, only you can open it)
3. Click **Create Space**.

## 2. Add the two files

In the new Space, open **Files → Add file → Upload files** and upload both
files from [`deploy/huggingface/`](deploy/huggingface/):

- `Dockerfile`
- `README.md` (replace the one the Space created; its header tells
  Hugging Face to use Docker on port 7860)

Commit, and the build starts. The first build takes about **15–25 minutes**:
it installs the packages, downloads the Spider databases (~200 MB) and the
DeepSeek model (~4 GB), and builds the schema files. Watch it under the
**Logs** tab. When the log shows `Uvicorn running on http://0.0.0.0:7860`,
the app is live at `https://huggingface.co/spaces/<your-name>/<space-name>`.

## 3. Optional: require a password

In the Space, open **Settings → Variables and secrets → New secret**:

- Name: `AXIOM_PASSWORD`
- Value: the password you want

The browser then asks for a login; type anything as the user name and the
password as the password. Remove the secret to make the app open again.

## Updating

The Space builds from the `main` branch on GitHub. After pushing new
commits, open **Settings → Factory rebuild** in the Space. A normal restart
reuses the cached build and keeps the old code.

To build another branch or fork, add a build variable `REF` (branch name)
or `REPO` (git URL) under **Settings → Variables and secrets**.

## If the build fails while downloading Spider

The Spider zip comes from the dataset's Google Drive link, which sometimes
refuses downloads ("Too many users have viewed or downloaded this file").
Upload `spider_data.zip` somewhere with a direct download link (for example
a free Hugging Face dataset repo: **New → Dataset**, upload the zip, then
copy the file's **download** link), add it as a build variable named
`SPIDER_ZIP`, and run **Factory rebuild**.

## What to expect on the free tier

- **Speed**: about 30–60 seconds per question on 2 vCPUs (5–20 s on an
  8-core laptop). Questions are answered one at a time; others wait.
  Repeated questions come from a cache.
- **Sleeping**: a free Space sleeps after 48 hours without visitors. The
  next visitor wakes it, which takes a minute or two while the model loads.
- **No storage**: the answer cache is lost on restart. Nothing else is
  written, since the databases are opened read-only.

## Safety measures already in place

- SQL runs in DuckDB with file access switched off and the database
  attached read-only, so model-written SQL cannot read server files,
  write files or change data.
- The web app refuses INSERT/UPDATE/DELETE-type queries outright.
- Questions are capped at 500 characters.

## Running the same container elsewhere

The Dockerfile works on any Docker host with ~8 GB of RAM:

```bash
docker build -t axiom deploy/huggingface
docker run -p 7860:7860 -e AXIOM_THREADS=4 axiom
```

Most free web hosts (Render, Railway, Vercel, Heroku) give 512 MB–1 GB of
RAM, which is not enough for a 7B model.
