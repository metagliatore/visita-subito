## v0.6.0 (2026-12-10)

### Feat

- **ricette**: download official PDF from FSE document detail page

### Fix

- **build**: include commute, deadline and donation in PyInstaller hiddenimports
- **ricette**: wait for prescription blob image instead of loader spinner
- **ricette**: download prescription preview from PrenotaOnline Dettaglio modal
- **scheduler**: do not set data_attuale from data_a on new monitors

## v0.5.1 (2026-12-01)

### Fix

- **portal**: adapt to the new FSE and PrenotaOnline portal version

## v0.5.0 (2026-11-21)

### Feat

- **donations**: integrate Buy Me a Coffee with dual action buttons (coffee and GitHub star)
- **docs**: add official Buy Me a Coffee badge and dedicated support section in README

### Fix

- **test**: freeze reference date in CLI reschedule test to prevent working-day deadline shifts

## v0.4.0 (2026-11-14)

### Feat

- **donations**: add post-booking support prompt and /dona command with configurable tiers
- **debug**: add on-demand priority portal screenshot command via Telegram and CLI
- **auth**: add robust SPID PosteID login with push, SMS OTP, and QR Code fallbacks

### Fix

- **telegram**: handle transient network errors on proposal callbacks and harden HTTPXRequest

## v0.3.0 (2026-11-07)

### Feat

- **issue**: add GitHub issue templates and /bug guidance command
- **commute**: add driving and public transit distance calculation from home to appointments
- **updater**: add startup welcome banner and automatic GitHub update checking
- **cli**: support buttons and action dispatch in CLI auth fallback and photo display
- add direct CieID app deep linking and dual instructions for QR auth
- implement CIE QR code capture and Telegram fallback
- **blacklist**: allow rejecting and blacklisting entire day from proposal
- **ui**: make time slot skip option explicit in Telegram and CLI prompts
- **matcher**: add time slot criteria filtering and UI selectors for monitoring
- **calendar**: embed cancellation VEVENT in .ics when rescheduling appointments
- **booking**: add fast-track auto-booking sniper mode with safety threshold
- **flows**: display current appointment date and advance in approval proposal
- **scheduler**: auto-stop reschedule monitors within 3 working days to prevent penalties

### Fix

- **scheduler**: remove unmerged commute reference from status_text
- **scheduler**: send debug screenshot via telegram on login failure

### Refactor

- **issue**: simplify to single /bug command and streamline issue guide
- **commute**: replace 'mezzi' with 'trasporto pubblico' across messages and docs

## v0.2.0 (2026-11-02)

### Feat

- **sound**: integrate native Linux PulseAudio/PipeWire playback using freedesktop chime
- **cli**: allow specifying custom date ranges and provinces in anticipa command
- **cli**: print help menu automatically upon successful login

### Fix

- **docker**: allow non-interactive startup without .env when configured via environment variables
- **cli**: harden wizard and terminal UI against invalid inputs and exceptions

## v0.1.0 (2026-11-01)

### Feat

- **cli**: add standalone terminal control interface and sound alerts
- **telegram**: allow generating .ics calendar events from existing appointments
- **portable**: add interactive setup wizard, PyInstaller spec, and GitLab/GitHub CI/CD pipelines
- send debug screenshots via Telegram and add multi-province search strategies
- **debug**: add customizable debug dump directory with screenshot references on error
- **auth**: implement interactive multi-level CIE login flow with Telegram OTP and QR fallback
- **blacklist**: add blacklist management for rejected proposals with telegram commands and expiration tracking
- **bot**: add /pause and /resume commands to toggle and control polling
- **auth**: implement interactive fallback and OTP callback for SPID SielteID
- **docker**: add Portainer-compatible stack and deployment guide
- **flow**: clarify post-booking monitoring option as anticipo search
- **auth**: add inspection study, selectors and auth providers for CIE and major SPID providers
- **flow**: prompt user post-booking to stop or continue monitoring as reschedule
- **auth**: add configurable authentication provider architecture for SPID and CIE
- **telegram**: auto-register bot commands via set_my_commands and run startup session concurrently
- **docker**: add Xvfb virtual display support and container entrypoint
- **booking**: proposta Maps, attesa loading lunga e scadenza proposta su TG
- monitor appuntamenti fascicolo sanitario regione lombardia

### Fix

- **build**: bundle appdirs and packaging hooks for standalone binary
- **ci**: resolve node24 action deprecations and pin ubuntu-24.04 runner
- **wizard**: harden input validation, handle KeyboardInterrupt/EOFError, and normalize dynamic base paths
- **flows**: prevent false booking failure and add active refresh to appointment check
- **browser**: add resilient Chrome/Chromium auto-discovery, invalid binary recovery, and clear diagnostics
- **core**: risoluzione criticità ciclo di vita monitor, anticipo orario e province
- **flows**: safe card matching in RescheduleFlow and NRE normalization in NewBookingFlow
- **scheduler**: automatically reset polling pause on monitor creation or complete removal
- **reschedule**: prevent polling skip and re-arm monitors in done state
- **flows**: verify booking outcome and confirm presence in 'I miei appuntamenti'
- **ricette**: prioritize bookable recipes over administrative accepted status
- **reschedule**: dynamic configurable timeout for loading 'I miei appuntamenti'
- risolto blocco e mancato re-login con /status e /poll
- **session**: keep browser alive after automated login and prevent loop
- **telegram**: add dedicated error handler for HTTP 409 Conflict diagnostics
- **core**: fix dead browser recovery on wake-up, thread locking, and push retry timeout
- resolve invalid css selectors, redundant timeouts, and reschedule conversion bugs
- **scheduler**: add post-navigation session verification to get_appuntamenti and get_ricette
- **docker**: clean stale Xvfb lock files on container restart
- **session**: ensure expired sessions trigger re-login and prevent false empty availability
- **core**: resolve edge cases in matcher, calendar, store, ricette and telegram bot
- **session**: handle login failures and notify on expired session in bot commands
- **new_booking**: chiudi le tab residue a ogni ciclo (RAM)
- **browser**: stato 'risultati' prima dello spinner in _stato_vista
- **monitoring**: nre corretto da parse_ricette + form atteso prima di compilare
- **session**: relogin robusto sotto nohup + riavvio driver se cambia headless
- add maps link for proposed date
- **booking**: provincia corretta negli slot, parser appuntamenti + notifiche /poll
