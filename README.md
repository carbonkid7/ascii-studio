# ASCII Studio

Turn album covers into full-colour, moving ASCII art that plays along with the song — right in your terminal.

![A cover rendered as moving ASCII](docs/demo.png)

Add a song and its cover (or several covers), and ASCII Studio reads the picture and the music to build an animation: the main subject glows with the loudness, sways with the bass, letters sparkle and little bubbles drift up on the beats. Everything runs locally and offline.

## Features

- **Desktop app** to add and remove songs, attach one or more cover images per song, preview the animation live, and tweak the look.
- **Terminal player** in 24-bit colour that fills the whole window.
- **Built from the cover**: the subject, glow colour and motion are worked out from each image automatically.
- **Audio-reactive**: loudness, bass and beat onsets drive the animation.
- **Real pause and seek**, multiple images per song, a song list, and auto-play of the next track — all in the same terminal.
- **Offline**: no network calls, no accounts. Your songs and covers never leave your machine and are not committed to git.

## Requirements

- macOS
- Python 3.10+ with tkinter (the python.org installer includes it)
- [ffmpeg](https://ffmpeg.org) (provides `ffplay`): `brew install ffmpeg`
- A truecolor terminal: Ghostty, iTerm2, WezTerm, Kitty, or the built-in Terminal on recent macOS

```sh
git clone https://github.com/carbonkid7/ascii-studio.git
cd ascii-studio
pip3 install -r requirements.txt
```

## Use it

### The app

Double-click **ASCII Studio.app**, or run `python3 studio.py`.

- **+ Add song**: pick an audio file (mp3, m4a, wav, flac…) and one or more cover images (Cmd-click to select several). They are copied into `songs/` and `covers/` and the look is built from the first cover.
- **Images**: click a thumbnail to show it; add or remove images per song.
- **Look**: adjust sway, glow, sparkle, bubbles, light sweep and glow colour. Changes are saved. *Rebuild look from cover* starts over.
- **Play in Terminal**: plays the selected song in the terminal. If a player is already open, it switches that player to the new song instead of opening another window.

A sample cover is in `examples/sample-cover.png` if you want to try it with any audio file of your own.

### The terminal

```sh
python3 play.py            # list your songs
python3 play.py <name>     # play one
```

| Key | Action |
| --- | --- |
| `space` | pause / resume |
| `←` `→` | seek 10 seconds |
| `[` `]` | previous / next song |
| `s` | song list (`↑` `↓`, `enter`) |
| `n` `p` or `1`–`9` | switch cover image |
| `f` | fill the screen / show the whole cover |
| `b` | background colour on / off |
| `q` | quit |

Add songs from the command line instead of the app:

```sh
python3 play.py add <name> --audio song.mp3 --cover cover1.png cover2.png --title "Title" --artist "Artist"
```

A bigger window or a smaller font gives a sharper picture.

## How it works

1. **Listen**: `ffmpeg` decodes the song once; loudness, bass energy and beat onsets are measured 60 times a second and cached in `.cache/`.
2. **Look**: the cover is scanned for its dominant colour to decide what the "subject" is and which colour it glows.
3. **Draw**: each frame the cover is resampled to the terminal grid, distorted and lit by the audio, mapped to a 70-character brightness ramp, and written with 24-bit ANSI colour, with each cell's background set to the cover colour.

## Project layout

```
play.py          terminal player, rendering engine, `add` command
studio.py        desktop app (tkinter)
ASCII Studio.app double-click launcher for the app
tracks.json      your song list (created on first add, not committed)
songs/ covers/   your audio and images (not committed)
examples/        an original sample cover
```

## License

MIT. The code is yours to use. Songs and cover art you add belong to their owners and stay on your machine.
