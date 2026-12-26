<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
    <img src="docs/images/banner-light.png" alt="Podcable: hear your whole PC on your HomePod. The app window reads: Your PC is playing on Living Room.">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/dannypaws222-hue/podcable/releases/latest"><img src="https://img.shields.io/github/v/release/dannypaws222-hue/podcable?label=download&color=157a5a" alt="Latest release"></a>
  <a href="https://github.com/dannypaws222-hue/podcable/actions/workflows/ci.yml"><img src="https://github.com/dannypaws222-hue/podcable/actions/workflows/ci.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-157a5a" alt="MIT licence"></a>
</p>

Podcable sends what your Windows PC plays to a HomePod, or to both halves of a stereo pair, over AirPlay 2. Music, games, video: anything with sound.

- **Lossless link.** ALAC at 44.1 kHz / 16 bit, the best format a HomePod takes live.
- **A real Windows output.** Choose HomePod in the sound menu like any other speaker.
- **Low delay.** 200 ms to start with, and 100 to 500 ms to choose from.
- **Real stereo pairs.** Make or split the pair in the Home app and Podcable follows.
- **Stays out of the way.** One small window, one tray icon, no account.

## Set up

You need Windows 10 or 11 (64-bit) and a HomePod on the same network.

1. **Let the PC in.** On your iPhone, open Home > **...** > Home Settings > Speakers & TV and choose **Anyone On the Same Network**.
2. **Install.** Download [Podcable-Setup.exe](https://github.com/dannypaws222-hue/podcable/releases/latest/download/Podcable-Setup.exe) and run it. Keep **Add "HomePod" to the Windows sound outputs** ticked.
3. **Play something.** Podcable connects to the first HomePod it finds; pick another one in the window. Then choose **HomePod** in the Windows sound output list (<kbd>Win</kbd>+<kbd>Ctrl</kbd>+<kbd>V</kbd> on Windows 11).

The installer is not signed, so Windows may show "Windows protected your PC". Choose **More info > Run anyway**, or [build it yourself](CONTRIBUTING.md). If Windows Firewall asks, allow Podcable on private networks.

### The HomePod output

While Podcable is connected, **HomePod** is in the Windows sound output list. Choose it there for everything, or for single apps in the volume mixer; your PC speakers stay silent. When you switch Podcable off or another device takes the HomePod, the entry goes away and Windows returns to the output you used before.

Windows only lists outputs that have a driver, so the installer offers to add [VB-CABLE](https://www.vb-cable.com) by VB-Audio. It is donationware: if you find it useful, consider a donation to its author. This is the one step that asks for an administrator. Restart Windows once if HomePod does not appear. Uninstalling Podcable removes the driver too.

You can also leave the driver out:

- Podcable then copies your normal Windows output, and your PC speakers play too, a moment earlier.
- Or rename an output you do not use to **HomePod** in Settings > System > Sound. Podcable then plays only what is sent there.

If you already use VB-CABLE for something else, the installer leaves it alone unless you tick the box.

## Use

![The window in three states: playing, taken over by another device, and switched off](docs/images/states.png)

The window says what is going on. Close it and the music keeps playing; the tray icon shows the state.

| Tray icon | Meaning |
|---|---|
| Green dot | Connected |
| Amber ring | Connecting |
| Grey with a bar | Switched off |
| Grey with a cross | Not connected; the window says why |

## When something is wrong

| You notice | Try |
|---|---|
| "Only accepts people in its Apple Home" | Step 1 of the setup |
| Looking for your HomePod, forever | Same Wi-Fi for PC and HomePod, no guest network, VPN off |
| The clock messages do not reach this PC | Allow Podcable in Windows Firewall on private networks |
| Another AirPlay app is in the way | Close other AirPlay senders and receivers on the PC |
| Connected, but no sound | Choose **HomePod** as the output in Windows |
| Crackling or gaps | Raise the delay. Turning Bluetooth off or using a network cable helps too |
| No window opens | Install Microsoft's [WebView2 runtime](https://developer.microsoft.com/microsoft-edge/webview2/); Windows 11 already has it |

Still stuck? [Open an issue](https://github.com/dannypaws222-hue/podcable/issues/new/choose) with the end of `%LOCALAPPDATA%\Programs\Podcable\data\podcable.log`.

## How it works

![Windows sound goes through Podcable, which captures, encodes and encrypts it, to one or two HomePods over Wi-Fi. The HomePods share a clock with the PC and ask again for lost packets.](docs/images/how-it-works.svg)

Every packet says when it must be heard, so both speakers of a pair play it at the same moment. The delay is the time a lost packet has to be sent again.

Good to know:

- Sound at another rate is converted to 44.1 kHz first. At 44.1 kHz / 16 bit it is sent unchanged, except for a blended one-frame correction now and then (none to about one a second in tests, depending on the output) that keeps the PC and HomePod clocks together.
- A picture on the PC is not delayed to match, so video and games run ahead of the sound by the chosen delay. Many video players can shift the sound to fit.
- The volume and mute keys change the HomePod while **HomePod** is the chosen Windows output. Without that entry, use the slider in the window.
- The microphones of a HomePod cannot be used. It offers no such thing to other devices.
- Tested with HomePod mini (2nd generation), alone and as a stereo pair. Other HomePods should work; reports are welcome. Other AirPlay speakers are not supported.
- AirPlay 2 has no public specification. An Apple update can break this.
- Podcable collects nothing. It talks only to your speakers, and its settings and log stay on your PC.

## Build and contribute

See [CONTRIBUTING.md](CONTRIBUTING.md) for running from source, tests and a map of the code.

## Credits and licence

[MIT](LICENSE). The code was written from scratch, with protocol facts learned from the sources of [WinPods](https://github.com/sheepy928/WinPods) and [pyatv](https://github.com/postlund/pyatv), and from the documentation of [saundo](https://github.com/4202217/saundo). The HomePod output uses VB-CABLE by [VB-Audio](https://vb-audio.com), donationware that the installer carries unchanged; it is not under the MIT licence. The installer includes other open source packages, among them pystray (LGPL-3.0); their licences are in its `licenses` folder.

Podcable is an independent project, not affiliated with or endorsed by Apple. HomePod, AirPlay and iPhone are trademarks of Apple Inc.
