# Putting the web app online for free

The app needs about 6 GB of RAM (DeepSeek-Coder 6.7B plus the embedder), so
typical free web hosts (Render, Railway, Vercel, Heroku: 512 MB–1 GB) cannot
run it. Hugging Face Spaces now requires a paid PRO plan for Docker Spaces;
only Static Spaces are free, and those cannot run Python.

Two options that cost nothing:

| | A. Cloudflare Tunnel from your PC | B. Oracle Cloud "Always Free" server |
|---|---|---|
| Cost | Free, no account | Free permanently (card needed for identity check only) |
| Online | Only while your PC is on | 24/7 |
| Link | Changes every restart | Fixed IP address |
| Setup | 2 minutes | About an hour |

---

## A. Cloudflare Tunnel from your own PC

Shares the app running on your computer through a public
`https://….trycloudflare.com` link.

1. Install cloudflared once (Windows: `winget install Cloudflare.cloudflared`;
   other systems: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).
2. Start the app with a password (anyone with the link can reach it):

   ```powershell
   $env:AXIOM_PASSWORD = "choose-a-password"
   .\venv\Scripts\python web_app.py
   ```

3. In a second terminal, open the tunnel:

   ```powershell
   cloudflared tunnel --url http://127.0.0.1:8765
   ```

   It prints a link like `https://some-random-words.trycloudflare.com`.
   Share that link and the password.

Keep both terminals open and the PC awake (Windows Settings → Power → Sleep:
Never). Closing either terminal takes the link offline; the next run gives a
new link. Cloudflare cancels requests that take over 100 seconds, so a
question that waits behind several others can show error 524; asking again
usually works.

---

## B. Oracle Cloud "Always Free" server

Oracle's free tier includes an ARM server with up to 4 CPU cores and 24 GB
RAM, which runs the same Docker image this repo builds.

### 1. Create the server

1. Sign up at https://www.oracle.com/cloud/free/ (choose a home region close
   to you; it cannot be changed later).
2. **Compute → Instances → Create instance**:
   - **Image**: Canonical Ubuntu 24.04
   - **Shape**: Ampere → `VM.Standard.A1.Flex`, **4 OCPUs, 24 GB memory**
     (marked "Always Free-eligible")
   - **Add SSH keys**: download the generated private key
3. Create. If it says *Out of capacity*, try another availability domain or
   try again later; free ARM capacity is often busy.

### 2. Open port 7860

- **Networking → Virtual cloud networks →** your VCN **→ Security Lists →
  Default → Add Ingress Rule**: source `0.0.0.0/0`, TCP, destination port `7860`.

### 3. Install and start the app

SSH in (`ssh -i <key> ubuntu@<public-ip>`) and run:

```bash
# Ubuntu images on Oracle block ports in iptables as well
sudo iptables -I INPUT -p tcp --dport 7860 -j ACCEPT
sudo apt-get update && sudo apt-get install -y docker.io iptables-persistent
sudo netfilter-persistent save

# Build (15-25 minutes: packages, Spider databases, the 4 GB model)
git clone https://github.com/SRBaggari/Axiom-SQL-Reflex-v4.git
sudo docker build -t axiom Axiom-SQL-Reflex-v4/deploy/huggingface

# Run, restarting automatically after reboots
sudo docker run -d --name axiom --restart unless-stopped -p 7860:7860 \
  -e AXIOM_THREADS=4 -e AXIOM_PASSWORD='choose-a-password' axiom
```

The app is then at `http://<public-ip>:7860`. Follow startup with
`sudo docker logs -f axiom`; it is ready at `Uvicorn running on http://0.0.0.0:7860`.

### Updating

```bash
sudo docker build --no-cache -t axiom Axiom-SQL-Reflex-v4/deploy/huggingface
sudo docker rm -f axiom
# then the same docker run command as above
```

`--no-cache` makes the build clone the latest code from GitHub.

### If the build fails while downloading Spider

The Spider zip comes from the dataset's Google Drive link, which sometimes
refuses downloads ("Too many users have viewed or downloaded this file").
Put `spider_data.zip` somewhere with a direct download link and pass it in:

```bash
sudo docker build --build-arg SPIDER_ZIP='https://…/spider_data.zip' -t axiom Axiom-SQL-Reflex-v4/deploy/huggingface
```

---

## Hugging Face Spaces (paid)

With a PRO plan, `deploy/huggingface/Dockerfile` and
`deploy/huggingface/README.md` are a ready-made Docker Space: create a Docker
Space, upload both files, and set `AXIOM_PASSWORD` as a secret if wanted.

---

## Safety measures already in place

- SQL runs in DuckDB with file access switched off and the database attached
  read-only, so model-written SQL cannot read server files, write files or
  change data.
- The web app refuses INSERT/UPDATE/DELETE-type queries outright.
- Questions are capped at 500 characters, and questions are answered one at
  a time.
