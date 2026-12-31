# NOOR QURAN MAX

Arabic-first Discord Quran bot using Python 3.11+, discord.py 2.x and FFmpeg.

## Features
- `/quran` and `/radio` have **no command options**. Discord therefore shows the normal **Send** action; after sending, the bot opens an interactive panel.
- `/quran`: choose one of the 114 Surahs and one of the four featured reciters, then start playback.
- `/radio`: choose a featured reciter; playback begins at Al-Baqarah and automatically continues through the Surahs.
- The bot automatically joins the voice channel configured by an administrator in `/setup`. Users do not need to join a voice channel first.
- Player controls: change reciter, previous, pause/resume, next and stop.
- `/setup`: interactive text-channel and voice-channel selectors, country/city configuration, and automatic Azkar interval (10–60 minutes).
- Automatic morning/evening Azkar messages at the selected interval, with a toggle.
- Prayer-time lookup and automatic prayer notifications for the configured city.
- `/ayah`, `/azkar`, `/daily_azkar`, `/prayer_times`, `/next_prayer`, `/reciters`, `/settings`, `/status`, `/help`.

## Install
1. Use Python 3.11 or newer.
2. Install FFmpeg on the host. Voice playback will not work without it.
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
4. Add `DISCORD_TOKEN` to the host's Secrets/Environment Variables. Do not share the token or upload a real `.env` file.
5. Invite the bot with `bot` and `applications.commands` scopes. Grant View Channels, Send Messages, Embed Links, Connect and Speak where needed.
6. Run:
   ```bash
   python bot.py
   ```
7. In the server, run `/setup`, select a text channel and a voice channel, choose the Azkar interval, and set country/city.
8. Run `/quran` or `/radio`, press Send, then use the interactive panel.

## Notes
- The interval menu offers 10, 15, 20, ... 60 minutes.
- The automatic Azkar scheduler sends the complete morning set from 05:00–16:59 local time and the complete evening set at other hours.
- Prayer calculations use AlAdhan API and the configured calculation method (`PRAYER_METHOD`, default 5).
- Audio playback uses external recitation streams; uptime depends on the hosting provider, network, Discord voice availability and the audio source. This project cannot guarantee 24/7 uptime.
- Country and city are entered in English in the setup modal. A timezone is selected automatically for common listed countries; other countries currently fall back to the configured default timezone.
- Discord's command panel Send action is the standard Discord UI for no-option slash commands; a bot cannot create a custom Send button inside the command picker.
