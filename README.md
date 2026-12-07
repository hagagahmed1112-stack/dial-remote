# Dial Remote

A Bluetooth remote with a glowing, geared dial: spin it to pick a command, and it runs when the dial stops, with a crown-style tick on every detent. It also has a volume knob, a full-screen trackpad and a keyboard.

There are two ways to use it.

| | Android app (APK) | Web page + computer program |
|---|---|---|
| Controls | Any device that accepts a Bluetooth keyboard and mouse: Windows, Mac, Linux, iPad, Android, many TVs | Windows, Mac and Linux computers running `dial_receiver.py` |
| Install on the other device | Nothing | Python + `dial_receiver.py` |
| Phone | Android 9 or newer | Chrome on Android, or Bluefy on iPhone |
| Typing | Key presses in the device's layout (English, or Arabic when the device is set to Arabic) | Any text, any language |

## Android app

1. Open **Releases** in this repo and download `DialRemote.apk` on your phone. Open it and allow installing from your browser if Android asks.
2. Open Dial Remote and allow the Bluetooth / Nearby devices permission.
3. Tap **Connect → Pair a new device**. On the computer, TV or tablet open Bluetooth settings, choose **Add device** and pick your phone.
4. Pick what the device is (Windows, Mac, Linux, iPad, Android, TV) so the shortcuts match. Next time the app reconnects by itself.

How commands work without any program on the other side:

| Command | Windows | Mac | Linux |
|---|---|---|---|
| Open website | Win+R, type the address, Enter | Spotlight, type the address, Enter | Alt+F2, `xdg-open address` |
| Open app | Start, type the name, Enter | Spotlight, type the name, Enter | Super, type the name, Enter |
| Lock | Win+L | Ctrl+Cmd+Q | Super+L |
| Restart / shut down | Win+X → U → R / U | Power key → R / Enter | Power key → Enter |
| Sleep, volume, media | Bluetooth system and media keys on every device | | |

Keep the other device's keyboard layout on English for commands and website addresses. Some phone makers switch off Bluetooth keyboard mode (HID device); the app says so if that's the case.

Every push to `main` builds a new APK with GitHub Actions and publishes it as a release. `android/app/dial-remote.keystore` is a fixed signing key so each new build installs over the last one; it only identifies this sideloaded hobby app and is not a Play Store key.

## Web page + computer program

1. On the computer: install Python 3.9+, then

   ```
   pip install bless pynput
   python receiver/dial_receiver.py
   ```

   It prints a 4-digit PIN. On a Mac allow Terminal under System Settings → Privacy & Security → Accessibility.
2. On the phone: open **https://hagagahmed1112-stack.github.io/dial-remote/** in Chrome, tap **Connect**, pick **Dial Remote**, and enter the PIN under Actions. Every push to `main` republishes this page from `web/index.html` (via the `gh-pages` branch).

## Layout

```
web/index.html               the whole remote UI (also bundled into the app)
receiver/dial_receiver.py    computer program for the web version
android/                     Android app: WebView + Bluetooth HID bridge
.github/workflows/           builds the APK
```
