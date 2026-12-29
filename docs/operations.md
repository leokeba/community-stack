# Operator Handbook & Operational Procedures

This handbook is written for volunteer infrastructure operators managing a live Community Communications Stack deployment.

---

## 1. Quick Reference & Common Commands

| Task | Command | Notes |
|---|---|---|
| Pre-flight check | `uv run community-stack check` | Validates config, secrets, directories, tools |
| Dry-run plan | `uv run community-stack plan` | Safe preview of what would be deployed |
| Deploy services | `uv run community-stack install` | Deploys all enabled Compose services |
| Service health | `uv run community-stack status` | Reports state of all managed containers |
| View service logs | `uv run community-stack logs matrix -f` | Tail and follow logs for any service |
| Create backup | `uv run community-stack backup` | Creates timestamped snapshot with DB dump |
| Verify backup | `uv run community-stack backup verify` | Cryptographic & structural verification |
| Isolated restore | `uv run community-stack restore --target /tmp/test --confirm` | Non-destructive restore drill |
| Safe upgrade | `uv run community-stack upgrade matrix` | Takes backup, pulls image, restarts |
| Vikunja lifecycle | `uv run community-stack service restart vikunja` | Optional task service; see [Vikunja operations](vikunja.md) |
| FacilMap lifecycle | `uv run community-stack service restart facilmap` | Optional maps service; see [FacilMap operations](facilmap.md) |
| Field Map lifecycle | `uv run community-stack service restart field-map` | Optional field observations; see [Field Map operations](field-map.md) |
| LibreBooking lifecycle | `uv run community-stack service restart librebooking` | Optional reservations; see [LibreBooking operations](librebooking.md) |
| Draft announcement | `uv run community-stack announce draft -t "Title" -b "Body"` | Saves privately without dispatch |
| Preview/publish | `uv run community-stack announce preview <id>` then `announce publish <id>` | Default output is local public HTML and feeds |
| Review channel deliveries | `uv run community-stack announce deliveries <id>` | Shows current publication states and attempt history |
| Record a manual result | `uv run community-stack announce outcome <id> instagram published --post-url "https://www.instagram.com/p/..." --actor "Organizer"` | Use `updated` or `withdrawn` for follow-up tasks; HTTPS post URLs are required for published/updated |
| Schedule a draft | `uv run community-stack announce schedule <id> --at "2026-11-02 09:30"` | Time is in `project.timezone`; `announce unschedule <id>` cancels |
| Run due retries | `uv run community-stack announce worker --once` | Runs queued deliveries now; the admin app also does this every 15 s |
| Export offline bundle | `uv run community-stack archive export` | Creates zero-dependency offline archive |
| Emergency killswitch | `uv run community-stack bridge disable --confirm` | Disconnects WhatsApp bridge immediately |
| Diagnostic report | `uv run community-stack doctor` | Non-destructive, secret-redacted audit |

The admin UI at `/admin` supports the same publishing lifecycle. Only the local
web-feed adapter is enabled by default. Matrix delivery requires explicit
configuration; ActivityPub/email adapter classes are prototypes and have not
been verified against live services.

For local development only, run the proxy with
`docker compose -f services/proxy/docker-compose.yml -f services/proxy/docker-compose.dev.yml up -d caddy`.
The development config provides the `http://localhost` routes; the production
Caddyfile intentionally does not serve admin or Matrix routes over plaintext HTTP.

Organizers each get their own account. The first account, created at
`/admin/setup`, is an **owner**. Owners and admins add accounts on the
Accounts page with one of four roles:

| Role | Can do |
| --- | --- |
| Owner | Everything, including managing other owners |
| Admin | Manage accounts (except owners) and publishing destinations, and publish |
| Publisher | Write, publish, edit and withdraw announcements |
| Reviewer | Read announcements and delivery history |

Role changes and disabled accounts take effect on the next page load, and a
password reset signs the account out everywhere. At least one active owner must
always remain. Sign-ins, failed sign-ins, account changes, publishing actions
and settings changes are recorded with time, account and client address on
the Activity log page, and kept for about 13 months.

### Review before publishing

Owners and admins can turn on **Review before publishing** on the Settings
page. From then on a draft is submitted for review, and someone other than the
person who submitted it (an owner, admin, publisher or reviewer) approves it or
sends it back with a note. Only approved announcements can be published or
scheduled, and editing a submitted, approved or scheduled announcement sends it
back to draft, so what is published is always what was approved. A published
announcement cannot be edited while review is on, because the edit would reach
every channel unreviewed: withdraw it and publish a corrected one. The dashboard
lists announcements waiting for your review, and each announcement shows its
review history.

For safety notices that cannot wait, owners and admins can publish without
review by giving a reason and their password; the reason is recorded in the
announcement's review history and the activity log. The server command line
(`community-stack announce publish`) is not subject to review.

### Your own fediverse account

On the Channels page, **Your own fediverse account** creates an ActivityPub
account for the community, for example `@announcements@ourtown.org` (the
website domain). Anyone on Mastodon or another fediverse server can search for
it and follow it; no account on another server is needed. Published
announcements are delivered to followers' servers as signed posts, with
formatting, the image and its description; edits update the post and
withdrawal deletes it. The account's signing key is generated on first use and
stored in the announcements database. Incoming follow requests are accepted
only with a valid HTTP signature from the following account. Caddy must route
`/ap/` and `/.well-known/webfinger` on the website domain to the announcements
service (the repository Caddyfile does, and `deploy-vps.sh` adds the routes to
an existing Caddyfile). Choose the account name carefully: changing it later
loses the followers.

### Text alerts (SMS)

Text alerts are sent from a spare Android phone with a SIM card running
[SMS Gateway for Android](https://sms-gate.app/): connect it on the Channels
page with the username and password the app shows. People sign up on the
website at `/subscribe`: they enter their number in international format, tick
the consent box, and confirm with a 6-digit code texted to them; `/subscribe/stop`
works the same way to leave. Codes expire after 15 minutes, allow five tries,
and are limited to three per number and ten per visitor address per day, to
protect people from unwanted texts and the community from costs. Every alert
ends with the stop address. Edits are not texted; withdrawing an announcement
sends a short correction. Numbers are stored next to the announcements
database and used only for these alerts. Caddy must route `/subscribe` to the
announcements service (the repository Caddyfile does, and `deploy-vps.sh` adds
the route).

### Signal (experimental)

Signal has no official interface for bots, so this is marked experimental and
off by default. Turn on **Signal** on the Services page to run
[signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api) inside
the stack; its API has no authentication, so it is only reachable on the
internal `signal_net` network it shares with the announcements service, and the
console only ever calls that one address. Then open the Signal linking page from
the Channels page, scan its QR code from Signal on a phone (Settings, Linked
devices), and choose the group to post to. Announcements are posted, edited and
deleted in that group. Use a dedicated Signal account and number: Signal may
block accounts that look automated. The linked account's keys are kept in
`data/signal` and included in backups.

### Matrix users

Owners and admins manage chat accounts on the **Matrix users** page. Synapse's
admin API is never exposed: the control agent sends each request from inside
the Synapse container, using a dedicated `@community-stack-admin` account it
creates on first use with Synapse's registration shared secret (its token is
kept in the root-only `data/agent/matrix-admin.json`). Registration stays
closed: create an account with a username and optional display name, and give
the person the temporary password shown once; they change it in Element under
Settings, Account. Resetting a password signs the account out everywhere and
deactivating an account both ask for your own password. Temporary passwords are
never written to either activity log.

### Telegram private channels

For a public channel, enter its `@username` on the Channels page. For a private
channel, add the bot as an administrator with permission to post, then copy a
message link from the channel. A link such as
`https://t.me/c/4464970877/2` means the channel ID is `-1004464970877`: enter
the `-100` prefix and the leading minus sign, not the message link or the
positive number. Telegram's channel settings are usually under **Edit channel
> Administrators > Add Admin**; wording can vary by client.

### Mirroring Matrix rooms

The **Mirroring** page (owners and admins) turns chosen Matrix rooms into a
source of announcements, using the stack's Matrix announcements account (the
one configured for the Matrix announcements channel). Invite that account to a
room, then add the room with three choices: whose messages count (room
moderators and admins, or everyone), whether a message is published right away
or becomes a draft for review, and which channels it goes to. From then on, a
new message's first line becomes the announcement title and the rest its
message; only its original sender can edit it. With review enabled, edits to
unpublished announcements return them to review, while edits to already
published messages are ignored; post a new message for a correction. Deleting a
message withdraws its announcement. Only messages sent after the room was added
are mirrored, at most ten announcements per room per hour, and the announcements
account's own posts are never mirrored back. When review before publishing is
on, mirrored messages always wait for review, submitted by `matrix:@sender`.

Edits and withdrawals of any announcement now go only to the channels that
received it, so a channel added later never gets a correction for a post it
never had.

### Writing announcements

Announcement messages use Markdown: `## Heading`, `**bold**`, `*italic*`,
`- list item` and `[link text](https://…)`. Line breaks are kept as typed. Raw
HTML is not allowed and is shown as text. The public feed, email, Matrix and
ActivityPub get the formatted version; Mastodon, Bluesky, Telegram, Discord,
Slack and WhatsApp get clean plain text without Markdown symbols.

The editor previews the formatted announcement and exactly what each channel
will receive, with character counts, as you type. For channels with a length
limit you can write custom text, for example a short version with hashtags for
Mastodon; leave it empty to send the title and message, shortened with a link
when too long. The announcement page shows the same previews after saving.

Drafts and editable scheduled announcements can have one image, added or changed
directly in the draft or edit form with a preview and a required description for
people who cannot see it.
Uploads must be JPEG, PNG, WebP or GIF and at most 10 MB; the server removes
location and camera metadata, applies the photo's rotation and resizes it to at
most 1600 pixels. Images stay private until the announcement is published, are
copied to the public feed (`/feed/media/`) at publication, and are removed from
it on withdrawal. The web feed, Mastodon, Bluesky, Discord, Slack, ActivityPub
and email send the image with its description; Matrix and Telegram do not yet,
which the announcement page points out.

Announcements sent often (meeting notices, food-bank days, alerts) can be
kept as **templates**: create them on the Templates page or save any
announcement as one from its page, then pick a template when creating a draft
to start with its title, message, author, tags and per-channel text filled in.

### Connecting channels

Owners and admins connect Mastodon, Bluesky, a Telegram channel, Discord,
Slack and a [listmonk](https://listmonk.app/) newsletter on the console's **Channels** page, which lists the steps for each one.
Credentials are stored in the announcements database on the server, are never
shown again after saving, and are deleted on disconnect; leave a secret field
blank to keep the saved value. "Test connection" checks the credentials without
posting, except for Slack, which offers no such check. Connected channels are
on by default and can be turned off on the Settings page.

| Channel | Long text | After an edit | After withdrawal |
| --- | --- | --- | --- |
| Mastodon | Shortened to 500 characters with a link | Post edited | Post deleted |
| Bluesky | Shortened to 300 characters with a link | Not sent (Bluesky has no edits) | Post deleted |
| Telegram channel | Shortened to 4,096 characters with a link | Message edited | Message deleted |
| Discord channel | Shortened to 2,000 characters with a link | Message edited | Message deleted |
| Slack channel | Shortened to 3,000 characters with a link | Not sent | Not sent |
| Email newsletter (listmonk) | Full text and image, sent to the chosen lists | Follow-up email | Correction email |

Server addresses must use HTTPS and resolve to public addresses, so a
connection cannot be pointed at services inside the server. Telegram, Discord
and Slack posts are only retried automatically after a rate-limit refusal; other
failed posts are not retried, because the platform may already have received
them. listmonk must be reachable over HTTPS from the internet; the connector
uses an API user and sends one Markdown campaign per announcement, named with
the announcement ID so a retry reuses the campaign instead of emailing
everyone twice. These connectors are tested against recorded API behaviour,
not yet against live accounts.

### Two-step login and account recovery

Everyone can turn on two-step login on their **My account** page: after
confirming their password they scan a QR code with an authenticator app (Aegis,
FreeOTP, Google Authenticator, 1Password and others) and receive ten single-use
recovery codes. Logging in then asks for the 6-digit code after the password;
each code works only once, and the code step allows five tries within five
minutes. Owners and admins should all turn it on; the Get started checklist
tracks this. If someone loses their phone and recovery codes, an owner or admin
turns it off for them on the Accounts page.

If nobody can log in, recover an account on the server, as the user that owns
the stack directory (not root):

```bash
cd /opt/community-stack
.venv/bin/community-stack admin list
.venv/bin/community-stack admin reset-password <username> --disable-two-step
```

This prints a temporary password once, signs the account out everywhere,
re-enables it if it was disabled, and records the reset in the activity log.

### Contact page (/connect)

Every community gets a stable page at `https://<your domain>/connect/` that lists
its official channels, social network accounts, an emergency note and recent
announcements. It is plain HTML with no JavaScript, so it still loads when the
announcements app is down. Put that address in every social profile.

Edit the profile on the console's **Community profile** page, which saves
through the control agent: validated, backed up first, and the previous file
kept. You can also describe the community in the optional `community:` block of
`community-stack.yaml` (see `config/example.yaml`); the console keeps the rest of
the file as it is but replaces comments inside the `community:` block. Missing settings fall back
to the project name and web domain, so older configurations keep working.

```bash
uv run community-stack connect show            # what the page lists, and why a channel is hidden
uv run community-stack connect render          # rebuild the page now
uv run community-stack connect generate-qr     # printable QR codes (SVG and PNG)
uv run community-stack connect export          # identity package: page, QR codes, community.json
```

The page is also rebuilt after every publish, edit or withdrawal. Logos are
re-encoded so metadata such as GPS location is removed; PNG, JPEG and WebP only.
Print QR codes at least 3 cm square. Offline archives include the same files
under `connect/`.

Before the first `connect render` on a new server, create the folder that the
landing page serves, owned by the announcements container's user:
`data/landing/connect` (UID/GID 1000 by default).

### Email updates

Email is sent through your own mail server. Connect it on the Channels page
with the server name, port, sending address and the public website address
(https). Once connected:

- `/connect` lists email, and `/subscribe/email` takes sign-ups.
- A sign-up is not active until the person opens the confirmation link in an
  email sent to that address. The link works once and expires after three days.
- Opening an unsubscribe link changes nothing; the person presses a button.
  Every announcement email carries its own signed unsubscribe link, and mail
  clients can unsubscribe with one click.
- A sign-up is limited to five requests an hour from one client and three a day
  for one address. Unconfirmed sign-ups are removed after a week.

The signing key is created on first use and kept in the announcements database.
Back it up with the database; without it, existing unsubscribe links stop working.

Consent wording is provisional until legal review is complete (decision D3).

Before inviting people, send a test message to an address you own:

```bash
uv run community-stack subscribers test-email --to you@example.org
```

Nothing is subscribed by this. Then check the message headers for SPF, DKIM
and DMARC results. Your domain should have:

- **SPF:** a TXT record that lists your mail provider, for example
  `v=spf1 include:mail.example.net -all`.
- **DKIM:** the signing key your mail provider gives you, published as a TXT
  record under the selector they name.
- **DMARC:** start with `v=DMARC1; p=none; rua=mailto:dmarc@example.org` to
  collect reports, then tighten to `quarantine` once mail passes.

Messages that fail these checks are often filtered as spam, whatever the content.
A test to a second provider catches most of these problems early.

### Delivery retries

Drafts can be scheduled from the announcement page or with `announce
schedule`. Times are entered in the community's time zone, set as an IANA name
in `project.timezone` (for example `Europe/Paris`; default UTC). The background
worker publishes a scheduled announcement within about 15 seconds of its time.
Editing keeps the schedule, and withdrawing or cancelling it stops publication.

Each channel delivery is stored as a job before it runs. A temporary failure
(a network error, HTTP 5xx or 429) on a channel that can safely repeat the
operation is retried automatically after 30 s, 2 min, 8 min, 32 min and 1 h,
up to 5 attempts in total. The admin app runs due jobs in the background every
15 seconds; set `COMMUNITY_STACK_EMBEDDED_WORKER=0` to turn that off and run
`community-stack announce worker` as a separate process instead, or
`COMMUNITY_STACK_WORKER_INTERVAL` to change the interval. Withdrawing an
announcement or disabling a channel cancels its pending retries. Pending jobs
are listed on the announcement's page under "Scheduled deliveries".

---

### Health and logs

The console's **Health** page (owners and admins, through the control agent)
checks free disk space, how old the latest backup is, the HTTPS certificates of
the web and Matrix domains, and whether every stack container is running and
healthy. It also shows the last 50, 200 or 500 lines of any service's logs.
Before logs leave the agent, every value from `.env`, saved channel
credentials, bearer tokens and Telegram bot tokens are replaced with
`[REDACTED]`; logs can still contain IP addresses and account names, which is
why the page is limited to owners and admins.

Nobody has to watch that page: set an address under **Email alerts** on the
**Backups** page (`operations.monitoring.alert_email`) and the agent runs the
same checks every 15 minutes. It writes when a check has been bad twice in a
row, when a warning becomes a problem, and when it is back to normal. Alerts use
the email connection from the Channels page, and the first message confirms that
they arrive. If one cannot be sent, the Health page says so. The agent runs on
the server, so it cannot report that the whole server is down.

### Services and settings

With the control agent installed, owners and admins change settings in the
console. The **Services and updates** page has one card per service (Matrix,
Element, the bridges, Signal, Vikunja, FacilMap, Field Map and LibreBooking),
grouped into Chat, Bridges and messaging, and Community apps. Each card shows
whether the service is on, its own settings, its software versions and any
links it needs, such as **Open Vikunja**. The community time zone is a card on
the **Community profile** page, and the backup schedule, retention and
encryption are a card on the **Backups** page.

Each card is reviewed and applied on its own, so a review only covers that
service's settings and warnings, and only asks for a password when one of them
needs it. Every change is shown as a review first, including the exact lines
of `community-stack.yaml` that will change. Applying it:

1. takes a safety backup (if that fails, nothing is changed);
2. saves the previous configuration as `community-stack.yaml.previous` and
   writes the new one in place, keeping its comments;
3. starts or stops the affected service and waits up to three minutes for it
   to be healthy;
4. restores the previous configuration and service state if it is not.

Stopping Matrix stops all community chat, so it asks for the person's password.

The cards come from the catalogue in `cli/community_stack/agent/service_catalogue.py`.
Each entry lists a service's settings, the checks that can refuse a change, the
warnings shown on review, and how the agent starts and stops it. A service can
add notices or actions to its card in
`cli/community_stack/admin/templates/services/<key>.html`.
Domains and Matrix federation remain operator-managed. Matrix announcement
delivery, room mirroring, and the optional WhatsApp bridge can be configured
from **Channels** and **Services** in the admin console. The **Get started** page lists the remaining
setup steps, and the dashboard links to it until they are done.

### Software updates

Each release of the stack pins tested versions of Caddy, nginx, Synapse,
PostgreSQL, Element and the WhatsApp bridge in its Compose files. After a new
release is installed, the Services page lists every component whose running
version differs from the release, with a link to the upstream release notes,
and an **Update** button per service. Updating takes a safety backup, pulls the
pinned images, restarts the service and waits for it to become healthy; if it
does not, the previous images are started again. Only the pinned versions can
be installed this way, and a PostgreSQL major-version change is refused
because it needs a database migration from the command line. Synapse migrates
its database when a new version first starts and older versions refuse to run
on it, so if a Synapse update fails after starting, the page names the safety
backup to restore instead of restarting the old version. The announcements
service itself is updated by deploying a new release.

### Control agent

The admin console's System page (owners and admins) shows service status and
can create a backup, check the latest backup, and run a restore drill. The
console never touches the server directly: it asks the **control agent**, a
small privileged service on the host, which accepts only a fixed list of
operations (see [ADR 0007](decisions/0007-control-agent.md)). Without the agent,
the System page says so and the rest of the console works as before.

Install it once on the server, from the stack directory:

```bash
sudo install -m 0644 services/agent/community-stack-agent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now community-stack-agent
sudo systemctl status community-stack-agent
```

The unit assumes the stack lives in `/opt/community-stack`, that the CLI is
installed in its `.venv`, and that the console runs as UID/GID 1000; edit the
`ExecStart` line if yours differ. The agent listens on
`data/agent/run/agent.sock`, which only the console's group can open, and
records every request in `data/agent/audit.log`. The restore drill asks for the
person's password again; the agent checks it itself and allows five wrong
attempts per 15 minutes. `deploy-vps.sh` restarts the agent after a deployment
if it is installed.

## 2. Maintenance Windows & Upgrades

### Maintenance Rules
1. **Never upgrade without a backup:** `community-stack upgrade` automatically creates a safety snapshot before modifying any container.
2. **One service at a time:** Upgrade services individually (e.g. `caddy` first, then `matrix`, `element`, and `announcements`).
3. **Off-peak scheduling:** Announce maintenance windows to the community at least 24 hours in advance using `community-stack announce create`.

The announcements application is built locally from the checked-out source:
take a backup, update the repository, then run
`uv run community-stack upgrade announcements`. This rebuilds the container
without pulling an application image from a registry.

### Upstream Software Release Tracking
Debian and Docker packages on the host are updated automatically by
`unattended-upgrades` (the Ansible `docker` role sets this up). A Docker update
restarts every container, which takes the services down for under a minute.

Dependabot opens monthly pull requests for new container images, Python
packages and GitHub Actions (`.github/dependabot.yml`). It cannot see versions
that come from a variable: check Vikunja, FacilMap, LibreBooking, Field Map and
their databases by hand. Read the release notes before merging, then deploy.

We pin all container images to explicit upstream releases:

| Service | Upstream Project | Pinned Release | Security Feed |
|---|---|---|---|
| Proxy | [caddyserver/caddy](https://github.com/caddyserver/caddy) | `2.11.9-alpine` | GitHub Releases / Advisories |
| Homeserver | [matrixdotorg/synapse](https://github.com/element-hq/synapse) | `v1.119.0` | Matrix Security Announcements |
| Database | [docker-library/postgres](https://github.com/docker-library/postgres) | `16-alpine` | PostgreSQL Release Notes |
| Web Client | [element-hq/element-web](https://github.com/element-hq/element-web) | `v1.11.70` | Element Web GitHub Releases |
| WhatsApp Bridge | [mautrix/whatsapp](https://github.com/mautrix/whatsapp) | `v26.10` (tag `v0.2610.0`) | mautrix-whatsapp Releases |

---

## 3. Incident Response Runbooks

### Incident A: Compromised Administrator Account
1. **Immediately revoke admin access token:**
   - Log into Synapse database or execute admin revocation.
   - Rotate `SYNAPSE_SECRET_KEY` and `SYNAPSE_REGISTRATION_SHARED_SECRET` in `.env`.
2. **Restart Synapse to invalidate existing sessions:**
   ```bash
   docker restart community_synapse
   ```
3. **Audit Matrix room permissions and moderators.**

### Incident B: Suspected WhatsApp Bridge Compromise or Account Ban
1. **Trigger Emergency Killswitch:**
   ```bash
   uv run community-stack bridge disable --confirm
   ```
2. **Unlink WhatsApp Web session** from the mobile device under **Settings > Linked Devices**.
3. **Verify Matrix is unaffected:**
   ```bash
   uv run community-stack status
   ```

### Incident C: Server Seizure, Hardware Loss, or Provider Eviction
1. **Activate Secondary Standby Host:**
   - Execute the standby playbook or launch clean Debian 12 VPS.
2. **Obtain off-host backup archive** from your independent S3/SFTP storage bucket.
3. **Run non-destructive restore:**
   ```bash
   uv run community-stack restore --target /opt/community-stack --confirm
   ```
4. **Repoint DNS records:** Update A/AAAA records to the new host IP.
5. **Start services:**
   ```bash
   cd /opt/community-stack
   uv run community-stack install
   ```

---

## 4. Decommissioning & Secure Data Erasure

When taking down a community infrastructure server permanently:
1. **Export final archive for community records:**
   ```bash
   uv run community-stack archive export -o /tmp/final_community_archive.zip
   uv run community-stack backup
   ```
2. **Halt all containers and remove volumes:**
   ```bash
   docker compose -f services/matrix/docker-compose.yml down -v
   docker compose -f services/proxy/docker-compose.yml down -v
   docker compose -f services/landing/docker-compose.yml down -v
   docker compose -f services/element/docker-compose.yml down -v
   ```
3. **Securely erase persistent data directories:**
   ```bash
   # Shred keys and database files
   find data/ -type f -exec shred -u -z -n 3 {} +
   shred -u -z -n 3 .env
   ```
4. **Delete cloud volumes and request VPS disk sanitization** from provider.
