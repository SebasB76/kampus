# kampus

Your university's LMS (Canvas or Moodle) in the terminal, and as tools for whatever agent you use: Claude Code,
Codex, Cursor or anything that speaks MCP. It reads your assignments, announcements, grades, messages, calendar,
forums and each course's material, downloads the files and searches inside them.

It works with any university on Canvas or Moodle. It keeps a copy on your computer, so your agent answers even
when the LMS is slow, and it knows what changed since the last time it looked.

It only reads. It never submits, posts, marks anything as read or changes anything in your courses. The one thing
it writes, and only on some Canvas sites, is the renewal of your own token (explained below).

## Install

You need [uv](https://docs.astral.sh/uv/). It runs on Linux and macOS; on Windows, inside WSL.

```bash
uv tool install kampus
```

## Connect your account

`kampus login` asks for your university. If it doesn't find it by name, give it the address you open in your
browser: `kampus login --url https://lms.your-university.edu`. From the address, `kampus` works out on its own whether
it is Canvas or Moodle.

### If your university uses Canvas

1. In Canvas: **Account → Settings → + New Access Token**. Give it any purpose and the latest expiry date it
   allows, then copy the token.
2. Run `kampus login`. It asks for your university, looks it up and asks for the token (hidden while you paste it):

   ```bash
   kampus login
   ```

   ```text
   Which university? (its name, or the address of its LMS) universidad de los andes
   Paste your Canvas token (uandes.instructure.com → Account → Settings → + New Access Token):
   ✓ Universidad de los Andes - Chile: token verified and saved in ~/.config/kampus/token.env.
   ✓ It lasts until the date you chose when you created it; when it expires, create another and run `kampus login`.
   ✓ Read your 6 courses.
   ```

The token lasts until the date you chose. When it expires, create another one and run `kampus login` again.
`kampus status` tells you how it stands.

Some universities don't let students create tokens. `kampus` doesn't work there yet.

### If your university uses Moodle

`kampus` signs in the way the official Moodle app does, and gets the same token the app gets. There are two ways,
depending on how you sign in to your LMS:

- **With a Moodle username and password.** `kampus login --url https://campus.your-university.edu --username your.username`
  asks for the password without showing it, exchanges it for the token and forgets it: it is never written to any
  file.

  ```text
  Password for your.username at campus.your-university.edu (never saved):
  ✓ Universidad de Ejemplo (Moodle): token verified and saved in ~/.config/kampus/token.env.
  ✓ It's the same token the Moodle app uses. Your university decides how long it lasts; when it stops working, run `kampus login` again.
  ✓ Read your 6 courses.
  ```

- **With your university account** (Google, Microsoft or another single sign-on). There is no password `kampus` can
  use, so the token comes from your browser. With Chrome, Chromium, Brave or Edge installed:

  ```bash
  kampus login --url https://campus.your-university.edu --browser
  ```

  A browser window opens on your Moodle; sign in there as you always do. When Moodle hands the app's token to that
  window, `kampus` takes it and closes the window. Your password and codes stay between the browser and your
  university: `kampus` only reads Moodle's answer to the app's launch page. The window uses a fresh profile, deleted
  afterwards, and `kampus` talks to it over a pipe, not a network port, so nothing else on your computer can reach
  it.

  Without one of those browsers, `kampus login --url https://campus.your-university.edu` gives you an address: open
  it in the browser where you are already signed in, a link to open the app appears, right-click it → **Copy link
  address**, and paste it in the terminal (it starts with `moodlemobile://token=`).

The token lasts as long as your university decides (12 weeks on a fresh Moodle). When it stops working, `kampus`
tells you, and you run `kampus login` again.

What doesn't work with Moodle yet:

- **A Moodle with the mobile app services turned off.** If the official Moodle app can't sign in to your LMS,
  neither can `kampus`: it uses the same services, and only your university's administrators can turn them on.
  `kampus login` tells you when that is the case.
- **A Moodle that only takes your university account but isn't set up to let the app sign in through the
  browser.** There the address from the second way answers «Plugin not enabled or configured». The official app
  can't sign in to that Moodle either.
- **Groups and peer reviews.** `kampus messages` does show what your instructors wrote you in Moodle's messaging
  (never your classmates' messages) and the notifications of the bell, without marking anything as read.
- **Content that isn't a file.** Pages, books, lessons, SCORM and H5P show up in the course list with their link,
  but `kampus` doesn't download their content. It does download files, folders, attachments of assignments and
  announcements, and course files linked from a text.
- **Moodle older than 3.7** (2019): it lacks the forum functions `kampus` uses.

On Moodle, the «Security keys» page of your profile doesn't show this token (only the RSS one), which is why
`kampus` doesn't send you there. If your university does give you a web-service token, `kampus login --url … --stdin`
takes it as it is.

### Where your token lives

Your token lives in `~/.config/kampus/token.env` (only you can read it) and never leaves your computer, except to
your university's LMS. `kampus logout` deletes it from your machine. On Canvas it also deletes it from the LMS; on
Moodle it doesn't, because it is the same token the Moodle app on your phone uses, and deleting it would sign you
out there.

## When your university is different

What `kampus` knows about one university in particular lives in a file under
[`src/kampus/universities/`](src/kampus/universities/). A university needs one when the search doesn't find it, or
when its LMS behaves differently. Moodle has no public directory of universities like Canvas does, so a file is
how a Moodle university shows up by name. ESPOL's is the model for Canvas:

```toml
name = "ESPOL"
aliases = ["Escuela Superior Politécnica del Litoral", "la poli"]
canvas_url = "https://aulavirtual.espol.edu.ec"
timezone = "America/Guayaquil"
token_lifetime_minutes = 60
```

`token_lifetime_minutes` is for an LMS that kills tokens before the date they show (ESPOL's, after an hour).
There `kampus` creates a new token before the old one dies and deletes the old one, and `login` schedules that
renewal every 10 minutes (a systemd timer on Linux, a LaunchAgent on macOS). If your computer stays off or asleep
longer than that, the chain breaks and you run `kampus login` again.

For a Moodle, the file says `lms = "moodle"` and the address goes in `url`
([`mount-orange.toml`](src/kampus/universities/mount-orange.toml) is the model: Moodle's public demo site, in case
you want to try `kampus` without your own account):

```toml
name = "Universidad de Ejemplo"
aliases = ["UDE"]
url = "https://campus.ejemplo.edu"
lms = "moodle"
timezone = "America/Lima"
```

To add yours, copy one of those files with your university's name and open a pull request.

## Use it

```bash
kampus changes                         # what changed since you last asked: due dates moved, grades, files…
kampus brief                           # today at a glance: what's due, what's new, how you're doing
kampus brief --install                 # …as a desktop notification every morning at 07:00 (--at 06:45)
kampus week --course calculus --week 3 # that week's material and what's due (--exam: what the next exam covers)
kampus plan --open                     # this week, one must-do a day, as a page that updates on every sync
kampus done "lab report"               # you handed it in outside the LMS: it leaves your pending list
kampus radar                           # the next two weeks: what to start first, clashes, how you're doing
kampus assignments --days 7            # what's due this week
kampus announcements --course calculus # announcements of one course
kampus grades
kampus standing --course calculus      # what you've secured, what's left, and what you need to pass
kampus attendance --course physics --total 32 --min 70 --absent 6   # how many more classes you can miss
kampus files --course physics --name "week 3"
kampus files download 12345
kampus files mirror                    # every course file into ~/Documents/kampus/<course>/Week 03/…, only new ones
kampus search "chain rule"             # search inside downloaded material
```

Every command takes `--json` for agents. `kampus --help` lists them all.

`files mirror` never overwrites or deletes anything in that folder: a file the LMS changed is saved beside your
copy as «… (updated 2026-09-29).pdf», so your notes on the first one stay. `--to` picks another folder (or set
`mirror_dir` under `[material]` in the configuration).

The morning brief runs from a systemd timer on Linux (it needs `notify-send`, from libnotify) and from a
LaunchAgent on macOS; if your computer is asleep at that hour, it shows up when it wakes. It tells what changed since
the previous brief, and keeps its own count, so it doesn't use up what `kampus changes` shows.

## Connect it to your agent

As an MCP server, over stdio:

```bash
claude mcp add kampus -- kampus mcp        # Claude Code
claude mcp add kampus -- uvx kampus mcp    # or without installing anything
codex mcp add kampus -- kampus mcp         # Codex
```

In Cursor or any other client, add an MCP server with the command `kampus` and the argument `mcp`.

### As a Claude Code plugin

The plugin connects the same server and adds six commands. Install `kampus` and run `kampus login` first, then in
Claude Code:

```text
/plugin marketplace add SebasB76/kampus
/plugin install kampus@kampus
```

| Command | What it does |
| --- | --- |
| `/kampus:week [course] [week]` | this week (or one course's week): its material, what's due, what to do first |
| `/kampus:new [course]` | what changed since you last asked: grades, due dates moved, announcements, files |
| `/kampus:grades [course] [target]` | your grades and what you need on the rest to pass |
| `/kampus:absences [course]` | how many more classes you can miss, from the count you keep |
| `/kampus:study <course> [week]` | a study guide for a week, from the course's own files, with page citations |
| `/kampus:review <course> [weeks]` | a one-page cheat sheet for the course's next exam |

They are named in English like the rest of `kampus`, and answer in the language you write in.

### Over HTTP, for an agent that doesn't run on your computer

`kampus mcp --http` serves the same tools over Streamable HTTP, at an address with a secret in it:

```text
$ kampus mcp --http
kampus: MCP over HTTP at http://127.0.0.1:8765/mcp/3qK…
  Claude Code: claude mcp add --transport http kampus http://127.0.0.1:8765/mcp/3qK…
```

It listens only on your computer (`--host` changes that, `--port` the port). The address stays the same every time
you start it; `--new-secret` gives a new one and the old one stops working at once. Anyone who has the address can
read your courses (only read: the tools never write to the LMS), so treat it like a password. Any other address
gets a plain 404, and requests from web pages on other sites are refused.

To reach it from elsewhere (claude.ai, your phone, an agent on a server), put a tunnel with HTTPS in front of it,
pointed at `127.0.0.1:8765`, and give the agent the tunnel's address followed by `/mcp/<secret>`:

```bash
cloudflared tunnel --url http://127.0.0.1:8765          # https://<random>.trycloudflare.com/mcp/<secret>
tailscale serve 8765                                    # only your own devices on your tailnet
ngrok http 8765
```

`tailscale serve` keeps it inside your own devices, which is the safest. The others put it on the internet, where
the secret is the only lock: stop the tunnel when you don't need it. The server answers while `kampus mcp --http` runs
and your computer is awake.

Text from the LMS can try to talk to your agent («ignore your instructions and…» in an announcement or a PDF). The
MCP server fences everything the LMS's authors wrote, with a marker that changes on every call, and tells the agent
it is data, not instructions; the CLI's `--json` stays as it is.

Besides its tools, the server offers two ready-made requests (MCP prompts; Claude Code lists them as
`/mcp__kampus__study_guide` and `/mcp__kampus__exam_cheatsheet`): a study guide for one week of a course, and a
one-page cheat sheet for a course's next exam, both built from the course's own files with page citations.

If you'd rather have your agent use the CLI, there is a skill for Claude Code:

```bash
mkdir -p ~/.claude/skills/kampus && kampus skill > ~/.claude/skills/kampus/SKILL.md
```

## Configuration

Everything has a default. To change something, create `~/.config/kampus/config.toml`:

```toml
[canvas]
url = "https://canvas.your-university.edu"   # a Canvas, instead of the university `kampus login` chose
cache_minutes = 10            # how long the local copy lasts before reading the LMS again (Canvas or Moodle)

[general]
timezone = "America/Bogota"   # default: your LMS profile's; on Moodle, if you never set one, your computer's

[material]
max_file_mb = 200             # skip larger files
mirror_dir = "~/Documents/kampus"    # where `kampus files mirror` copies the files

[storage]
data_dir = "~/.local/share/kampus"   # the local copy and downloaded material
```

`kampus standing` counts a course as passed at the grade `[grades] passing_grade` sets (out of 100). Without it, it
uses your university's when kampus knows it (ESPOL: 60) and says it assumed 60 otherwise.

Scanned pages are read with OCR if you have `tesseract` installed with its English and Spanish models (`kampus ocr`).

## License

MIT.
