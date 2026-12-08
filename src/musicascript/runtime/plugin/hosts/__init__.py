"""Plugin host backends. Each is imported lazily and only inside the plugin worker process.

- `avfoundation`: AU v2/v3 via Apple's AVAudioEngine offline manual rendering, through PyObjC
  (MIT). Optional extra `musicascript[au]`. macOS only.
- `pedalboard_host`: VST3 (and AU) via Spotify's pedalboard (GPL-3.0). Optional extra
  `musicascript[plugins]`; never imported by core modules (see ADR-0005).
"""
