# Deck

Turn a **Google Nest Hub** into a customizable touch stream deck for macOS — no cloud servers, no subscriptions, and no third-party hosting.

<p align="center">
  <img src="assets/screenshot-hub.png" alt="Deck touch grid on a Google Nest Hub" width="760" />
</p>

## What It Does

- **Touch control grid on your Nest Hub** — Tap squares to toggle mic/volume, launch Mac apps, open links, control Spotify/Music, toggle Dark Mode, sleep displays, or run custom shell scripts.
- **Live info tiles** — Shows real-time clock, date, Mac battery, mic status, volume, or any shell command output (with optional status tint colors).
- **Drag-and-drop visual editor** — Open **Edit squares…** from the macOS menu bar icon to arrange grids (`3×2` up to `6×4`), pick colors, add installed apps or URLs, and push changes to your Hub instantly.
- **Optional desk-aware auto-start** — Optionally tie Deck to a specific external display (`desk_display`) so the menu bar icon, daemon, and ports stay completely off when you leave your desk.
- **Respects your Hub** — Only replaces the Nest Hub's ambient photo frame. If you're playing music, YouTube, or casting something else, Deck waits until the Hub is idle.

## Requirements

- **macOS 13+** with Xcode Command Line Tools (`xcode-select --install`)
- **Python 3.10+** (or [`uv`](https://docs.astral.sh/uv/))
- **Google Nest Hub** (1st or 2nd gen, or Nest Hub Max) on the same Wi-Fi network as your Mac
- **Google Cast Developer account** ($5 one-time registration fee from Google — required so your Nest Hub is allowed to load your local Cast receiver page)

---

## Setup Guide (Step by Step)

Google Nest Hubs only load custom Cast apps that are registered under your own Google Cast Developer Console account, and only on devices registered as **Test Devices** on that account. You do **not** need to publish the app publicly or pay for any hosting — the page is served directly from your Mac on your local Wi-Fi.

### Step 1: Register a Google Cast Developer Account ($5 one-time fee)

1. Go to the [Google Cast SDK Developer Console](https://cast.google.com/publish) and sign in with your personal Google account.
2. Pay Google's **$5 one-time registration fee** to unlock the Cast Developer Console.

### Step 2: Register Your Nest Hub as a Test Device

1. Find your Nest Hub's **12-character Serial Number**:
   - Open the **Google Home** app → tap your Nest Hub → **Settings (gear)** → **Device information** → **Technical information** (or check the sticker on the underside of the Hub).
2. In the [Cast Developer Console](https://cast.google.com/publish), scroll to **Cast Receiver Devices** and click **Add New Device**.
3. Enter the Serial Number and a description (e.g., `Office Nest Hub`), then click **OK**.
4. Wait ~10–15 minutes until the device status changes from *Waiting for registration* to **Ready for Testing**.
5. **Important:** Reboot your Nest Hub (unplug for 5 seconds or reboot via the Google Home app) *after* it shows **Ready for Testing**. Until it reboots, the Hub will reject your custom app with `NOT_FOUND`.

### Step 3: Reserve Your Mac's Local IP Address (Recommended)

Because the Cast Console points your Nest Hub to your Mac's local IP (`http://<your-mac-ip>:8766/`), reserve a static local IP (DHCP reservation) for your Mac in your Wi-Fi router's admin panel so the address doesn't change after reboots.

You can check your Mac's current Wi-Fi IP with:

```sh
ipconfig getifaddr en0
```

### Step 4: Create a Custom Receiver App in the Cast Console

1. In the [Cast Developer Console](https://cast.google.com/publish), click **Add New Application** → **Custom Receiver**.
2. Fill in:
   - **Name:** `Deck` (or anything you like)
   - **Receiver Application URL:** `http://<your-mac-ip>:8766/` (e.g. `http://192.168.1.50:8766/`)
   - Check **Supports Google Cast for Display** (and **Guest Mode** off)
3. Click **Save**. **Do not click Publish** — leave it unpublished so only your registered test device(s) can load it.
4. Copy the 8-character **Application ID** shown next to your app (e.g. `A1B2C3D4`).

### Step 5: Install & Configure Deck on Your Mac

```sh
git clone https://github.com/travispamaral/hub-deck.git
cd hub-deck
./install.sh
./setup.sh
```

What each script does:
- `./install.sh` — Creates a local `.venv` from pinned `requirements.lock`, compiles the native Swift menu bar helper into `/Applications/Deck.app`, and installs a LaunchAgent so Deck starts at login.
- `./setup.sh` — Scans your Wi-Fi to auto-discover your Nest Hub (name, IP, and Cast UUID), detects your Mac's LAN IP, prompts for your 8-character Cast Application ID and optional desk monitor match, and writes your config to `~/Library/Application Support/Deck/config.json`.

Once configured, open `/Applications/Deck.app` (or click the **grid icon** in your macOS menu bar) → **Show on Hub** and **Edit squares…**.

> On first launch, macOS will ask for **Local Network** permission (to talk to your Nest Hub) and **Automation** permission when you tap actions like mic/volume/Dark Mode. Click **Allow**.

---

## Customizing Actions & Layouts

- **Apps & Links:** Add them directly in the browser editor (**Edit squares…** → **Add app** / **Add link**). They are stored in `~/Library/Application Support/Deck/actions.user.json`.
- **Custom Shell Actions:** Copy `actions.json` to `~/Library/Application Support/Deck/actions.json` and edit it there (your personal file overrides the repo's default and won't be touched by `git pull`).
  - `"run"` executes when tapped.
  - `"value"` runs on refresh to display live text. End the output with ` #rrggbb` (e.g. `Muted #6b2424`) to dynamically tint the square.
- **Desk-Only Mode:** Set `"desk_display": "LG"` (or `"Studio Display"`, etc.) in `~/Library/Application Support/Deck/config.json` to run Deck only while that display is connected. Leave `"desk_display": ""` to keep Deck active everywhere.
- **Optional Second Screen (`meet`):** If you set `"meet_detect"` to a shell command that exits `0` during calls, Deck automatically switches to your `In a Meet call` layout while in a call and switches back when done.

## Architecture & Security

Deck is designed to keep your Mac locked down on a shared Wi-Fi network:

- **Hub page server (`<lan-ip>:8766`)** — Serves only one static file (`hub/index.html`) exclusively to your Nest Hub's IP address, and only runs while the deck is actively showing.
- **One-way command boundary** — The Nest Hub holds no credentials, data, or shell commands. Taps send only a square index (`{ "type": "tap", "i": 3 }`) over a verified sender-locked Cast channel; your Mac looks up and executes the action locally.
- **Localhost-only editor (`127.0.0.1:8767`)** — Requires a 256-bit random token stored at `~/Library/Application Support/Deck/token` (mode `0600`), validates `Host` and `Origin` headers (blocking DNS rebinding and CSRF), sets a strict Content Security Policy, and can only add installed macOS apps or `http`/`https` links — never arbitrary shell commands.

## Troubleshooting

- **Hub shows `NOT_FOUND` or refuses to launch:** Verify the Nest Hub shows **Ready for Testing** in the Cast Console and that you **rebooted the Hub** afterward. Double-check the 8-character `app_id` in `~/Library/Application Support/Deck/config.json`.
- **Hub opens the app then closes ("did not load the page from this laptop"):** Your Mac's LAN IP changed or doesn't match the Receiver Application URL in the Cast Console, or macOS Firewall / Local Network permission is blocking incoming port `8766`. Run `ipconfig getifaddr en0` and confirm it matches both the Cast Console and `config.json`.
- **View logs:** Click the Deck menu bar icon → **Open log** (`~/Library/Logs/Deck/deck.log`).

## Uninstall

```sh
./uninstall.sh
rm -rf /Applications/Deck.app
```

Your saved config and layout remain in `~/Library/Application Support/Deck/` unless you remove that folder too.

## License

MIT — see [LICENSE](LICENSE).
