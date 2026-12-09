#!/usr/bin/env python3
"""Play a song in the terminal while its cover art moves as full-colour ASCII.

    python3 play.py co2                 # track from tracks.json
    python3 play.py co2 --audio ~/x.mp3 # point at the audio file directly

Keys: space pause/resume, left/right seek 10 s, [ ] previous/next song, s song list,
      n/p or 1-9 switch cover image, f fill/fit screen, b background colour, q quit.
"""
import argparse, json, os, select, shutil, subprocess, sys, termios, time, tty
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
RAMP = np.array(list(" .'`^\",:;Il!i><~+_-?][}{1)(|/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$"))
NR = len(RAMP)
CELL = 2.1            # a terminal cell is about 2.1x taller than wide
AUDIO_EXT = ('.mp3', '.m4a', '.wav', '.aac', '.flac', '.aiff', '.aif', '.caf', '.ogg')
BUBBLES = '.∘o°'


# ---------------- audio ----------------
def analyse(path, fps=60):
    """Loudness, bass and beat-onset curves, one value per 1/fps second. Cached in .cache/."""
    cache = os.path.join(HERE, '.cache', '%s-%d.npz' % (os.path.basename(path), int(os.path.getmtime(path))))
    if os.path.isfile(cache):
        z = np.load(cache)
        return dict(fps=int(z['fps']), rms=z['rms'], bass=z['bass'], flux=z['flux'], dur=float(z['dur']))
    sr = 11025
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.float32)
    hop = sr // fps
    n = max(1, len(x) // hop)
    x = x[:n * hop]
    norm = lambda a: np.clip(a / (np.percentile(a, 98) + 1e-9), 0, 1.2)
    rms = norm(np.sqrt((x.reshape(n, hop) ** 2).mean(1)))
    lo = np.convolve(x, np.ones(48) / 48, 'same')            # rough low-pass, under ~200 Hz
    bass = norm(np.sqrt((lo.reshape(n, hop) ** 2).mean(1)))
    flux = norm(np.maximum(0, np.diff(bass, prepend=bass[0])))
    out = dict(fps=fps, rms=rms, bass=bass, flux=flux, dur=len(x) / sr)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    np.savez(cache, **out)
    return out


DEFAULT_STYLE = dict(mask='dark', hue=0, accent=[200, 30, 25], sway=1.0, pulse=1.0, sparkle=1.0, bubbles=True, glint=True)


def derive_style(cover_path):
    """Read a cover and decide how it should move: what the subject is and which colour it glows."""
    im = Image.open(cover_path).convert('RGB').resize((96, 96))
    hsv = np.asarray(im.convert('HSV')).reshape(-1, 3).astype(float)
    rgb = np.asarray(im).reshape(-1, 3).astype(float)
    st = dict(DEFAULT_STYLE)
    sel = (hsv[:, 1] > 90) & (hsv[:, 2] > 50)
    if sel.mean() > 0.08:                       # a strong colour runs through it: that colour is the subject
        hist = np.bincount((hsv[sel, 0] // 8).astype(int), minlength=32)
        hue = int(hist.argmax()) * 8 + 4
        dh = np.minimum(abs(hsv[:, 0] - hue), 256 - abs(hsv[:, 0] - hue))
        acc = rgb[sel & (dh < 14)].mean(0)
        st.update(mask='hue', hue=hue)
    else:                                       # muted cover: the darker shapes are the subject
        lum = rgb @ [.299, .587, .114]
        acc = rgb[lum > np.percentile(lum, 85)].mean(0)
        st['mask'] = 'dark'
    st['accent'] = [int(v) for v in np.clip(acc * 1.15 + 10, 0, 255)]
    return st


def covers_of(meta):
    """All cover images of a track (older entries have a single 'cover')."""
    return list(meta.get('covers') or [meta['cover']])


def style_for_image(meta, path, index):
    """The track's look (user tweaks) applied to one of its images: subject/colour read from that image."""
    st = style_of(meta, os.path.join(HERE, covers_of(meta)[0]))
    if index > 0:
        auto = derive_style(path)
        st['mask'], st['hue'] = auto['mask'], auto['hue']
    return st


def style_of(meta, cover_path):
    st = dict(DEFAULT_STYLE)
    st.update(meta.get('style') or (dict(mask='red') if meta.get('subject') == 'red' else derive_style(cover_path)))
    return st


def find_audio(base):
    p = os.path.join(HERE, base)
    if os.path.isfile(p):
        return p
    for ext in AUDIO_EXT:
        if os.path.isfile(p + ext):
            return p + ext
    return None


# ---------------- picture ----------------
class Cover:
    def __init__(self, path, style=None):
        self.st = style or derive_style(path)
        self.born, self.intro = 0.0, 3.5
        self.src = Image.open(path).convert('RGB')
        self.size, self.fill = None, True
        self.motes = []

    def fit(self, cols, rows, fill=True):
        """fill: cover the whole area (crop the edges). Otherwise show the whole cover, centred."""
        if fill:
            w, h = max(1, cols), max(1, rows)
        else:
            w = min(cols, int(rows * CELL))
            h = max(1, int(w / CELL))
        if (w, h, fill) == self.size + (self.fill,) if self.size else False:
            return False
        self.size, self.fill = (w, h), fill
        src = self.src
        if fill:                                   # centre-crop the cover to the screen's shape
            sw, sh = src.size
            want = w / (h * CELL)                  # width / height in pixels
            if sw / sh > want:
                cw = int(sh * want)
                src = src.crop(((sw - cw) // 2, 0, (sw - cw) // 2 + cw, sh))
            else:
                chh = int(sw / want)
                top = int((sh - chh) * 0.4)        # keep a little more of the top (faces, titles)
                src = src.crop((0, top, sw, top + chh))
        self.cropped = src
        self.img = np.asarray(src.resize((w, h), Image.LANCZOS), np.float32)
        R, G = self.img[..., 0], self.img[..., 1]
        m = self.st.get('mask', 'dark')
        if m == 'red':                                                    # a red-tinted subject (co2)
            self.red = np.clip(((R - G) - 50) / 80, 0, 1)
        elif m == 'hue':                                                  # everything near the cover's main colour
            hsv = np.asarray(self.cropped.resize((w, h), Image.LANCZOS).convert('HSV'), np.float32)
            dh = np.minimum(abs(hsv[..., 0] - self.st['hue']), 256 - abs(hsv[..., 0] - self.st['hue']))
            self.red = np.clip((26 - dh) / 12, 0, 1) * np.clip((hsv[..., 1] - 50) / 60, 0, 1)
        else:                                                             # the darker shapes
            lum = (0.299 * R + 0.587 * G + 0.114 * self.img[..., 2]) / 255
            self.red = np.clip((0.6 - lum) / 0.3, 0, 1)
        yy, xx = np.mgrid[0:h, 0:w]
        self.yy, self.xx = yy, xx
        self.seed = np.random.rand(h, w)
        self.motes = []
        return True

    def frame(self, t, e, use_bg=True):
        """Return chars (h,w), fg (h,w,3), bg (h,w,3) for time t and energy e."""
        h, w = self.size[1], self.size[0]
        # 1. slow heat-haze sway through the portrait, stronger on the bass
        st = self.st
        amp = (0.35 + 1.8 * e['bass']) * st['sway']
        rows = np.arange(h)
        off = amp * np.sin(rows * 0.33 + t * 1.6) * np.clip((rows / h - 0.34) * 6, 0, 1)
        xf = np.clip(self.xx - off[:, None], 0, w - 1.001)
        x0 = xf.astype(int)
        f = (xf - x0)[..., None]
        img = self.img[self.yy, x0] * (1 - f) + self.img[self.yy, np.minimum(x0 + 1, w - 1)] * f
        red = self.red[self.yy, x0]

        # 2. the portrait breathes with the loudness
        breath = 1 + (0.05 * np.sin(t * 0.9) + 0.42 * e['level']) * st['pulse']
        img = img * (1 + (breath - 1) * red)[..., None]

        # 3. a soft light sweeps across the signature now and then
        p = ((t * 9) % (w * 2.2)) - w * 0.4
        d = (self.xx + (h - self.yy) * 1.2) - p
        sweep = np.exp(-(d / 5) ** 2) * (self.yy < h * 0.32) * bool(st['glint'])
        img = img + sweep[..., None] * 38

        img = np.clip(img, 0, 255)
        lum = (0.299 * img[..., 0] + 0.587 * img[..., 1] + 0.114 * img[..., 2]) / 255
        # letters are ink: on light paper they darken it, on the dark portrait they light it up
        light = lum > 0.5
        dens = np.where(light, (1 - lum) * 2, lum * 2) ** 1.35 if use_bg else lum
        idx = (np.clip(dens, 0, 1) * (NR - 1)).astype(int)

        # 4. letters shimmer on each beat
        jit = np.random.rand(h, w) < (0.008 + 0.14 * e['flux']) * st['sparkle']
        idx = np.where(jit, idx + np.random.randint(-5, 6, (h, w)), idx)
        idx = np.clip(idx, 0, NR - 1)
        chars = RAMP[idx]
        L = light[..., None]
        fg = np.clip(np.where(L, img * 0.6, img * 1.6 + 28), 0, 255) if use_bg else np.clip(img * 1.1 + 10, 0, 255)
        bg = np.where(L, img * 0.92, img * 0.62)

        # 5. opening: the cover resolves out of random letters
        rt, intro = t - self.born, self.intro
        if 0 <= rt < intro:
            hide = self.seed > (rt / intro) ** 1.4
            noise = RAMP[np.random.randint(1, NR, (h, w))]
            chars = np.where(hide, noise, chars)
            dim = (0.15 + 0.5 * rt / intro)
            fg = np.where(hide[..., None], fg * dim, fg)
            bg = np.where(hide[..., None], bg * dim * 0.4, bg)

        # 6. little breath bubbles drift up from the portrait on the beats
        if st['bubbles'] and e['flux'] > 0.45 and len(self.motes) < 60:
            for _ in range(1 + int(e['flux'] * 3)):
                self.motes.append([np.random.uniform(w * 0.15, w * 0.95), np.random.uniform(h * 0.55, h * 0.95),
                                   np.random.uniform(.25, .6), np.random.uniform(-.2, .2), 0.0, np.random.uniform(2.5, 5)])
        keep = []
        for m in self.motes:
            m[1] -= m[2] * e['dt'] * 6
            m[0] += m[3] * e['dt'] * 6 + 0.15 * np.sin(t * 2 + m[2] * 9)
            m[4] += e['dt']
            x, y = int(m[0]), int(m[1])
            if m[4] < m[5] and 0 <= x < w and 0 <= y < h:
                a = 1 - m[4] / m[5]
                chars[y, x] = BUBBLES[min(3, int(m[4] / m[5] * 4))]
                fg[y, x] = fg[y, x] * (1 - a) + np.array(st['accent'], float) * a
                keep.append(m)
        self.motes = keep
        return chars, fg, bg


# ---------------- output ----------------
def to_ansi(chars, fg, bg, use_bg, left, top):
    fq = (fg.astype(np.uint8) & 0xFC).tolist()
    bq = (bg.astype(np.uint8) & 0xFC).tolist()
    out = ['\x1b[H', '\n' * top]
    pad = ' ' * left
    for y in range(chars.shape[0]):
        row, fr, br = chars[y], fq[y], bq[y]
        line = ['\x1b[0m', pad]
        lf = lb = None
        for x in range(len(row)):
            c = fr[x]
            if c != lf:
                line.append('\x1b[38;2;%d;%d;%dm' % (c[0], c[1], c[2]))
                lf = c
            if use_bg:
                b = br[x]
                if b != lb:
                    line.append('\x1b[48;2;%d;%d;%dm' % (b[0], b[1], b[2]))
                    lb = b
            line.append(row[x])
        line.append('\x1b[0m\x1b[K\n')
        out.append(''.join(line))
    return ''.join(out)


def fmt(s):
    s = max(0, int(s))
    return '%d:%02d' % (s // 60, s % 60)


def status(meta, t, dur, paused, levels, width, img='', fill=True):
    bars = ''.join('▁▂▃▄▅▆▇█'[min(7, int(v * 8))] for v in levels)
    left = f'  {"❚❚" if paused else "▶"}  {meta["title"]} · {meta["artist"]}{img}   {bars}  {fmt(t)} '
    right = f' {fmt(dur)}   space pause · ←/→ seek · [ ] song · s songs · n/p image · f {"fit" if fill else "fill"} · q quit  '
    if width - len(left) - len(right) < 12:
        right = f' {fmt(dur)}   [ ] song · s songs · q quit  '
    if width - len(left) - len(right) < 12:
        right = f' {fmt(dur)}  '
    n = max(0, width - len(left) - len(right))
    done = int(n * min(1, t / dur)) if dur else 0
    return ('\x1b[38;2;232;200;160m' + left + '\x1b[38;2;200;40;35m' + '━' * done +
            '\x1b[38;2;90;80;70m' + '─' * (n - done) + '\x1b[38;2;232;200;160m' + right + '\x1b[0m\x1b[K')


def preview(cover, an, at, cols, rows, use_bg, path):
    """Render one frame to a PNG, for checking the look without a terminal."""
    from PIL import ImageDraw, ImageFont
    cover.fit(cols, rows)
    t0 = 0.0
    e = dict(level=.3, bass=.3, flux=0, dt=1 / 30)
    while t0 < at:                                   # step through time so bubbles exist
        i = min(len(an['rms']) - 1, int(t0 * an['fps'])) if an else 0
        if an:
            e.update(level=an['rms'][i], bass=an['bass'][i], flux=an['flux'][i])
        chars, fg, bg = cover.frame(t0, e, use_bg)
        t0 += 1 / 30
    font = ImageFont.truetype('/System/Library/Fonts/Menlo.ttc', 14)
    cw, ch = 8.43, 17.7
    h, w = chars.shape
    im = Image.new('RGB', (int(w * cw), int(h * ch)), (0, 0, 0))
    dr = ImageDraw.Draw(im)
    for y in range(h):
        for x in range(w):
            if use_bg:
                dr.rectangle([x * cw, y * ch, (x + 1) * cw, (y + 1) * ch], fill=tuple(int(v) for v in bg[y, x]))
            dr.text((x * cw, y * ch), chars[y, x], font=font, fill=tuple(int(v) for v in fg[y, x]))
    im.save(path)


def add_track(argv):
    ap = argparse.ArgumentParser(prog='play.py add', description='Add a song: copies files in and updates tracks.json')
    ap.add_argument('name', help='short name you will type to play it, e.g. loving_machine')
    ap.add_argument('--audio', required=True, help='song file (mp3, m4a, wav, flac)')
    ap.add_argument('--cover', required=True, nargs='+', help='one or more cover images (png, jpg)')
    ap.add_argument('--title')
    ap.add_argument('--artist', default='')
    a = ap.parse_args(argv)
    import shutil as sh
    audio, covers = os.path.expanduser(a.audio), [os.path.expanduser(c) for c in a.cover]
    for f in [audio] + covers:
        if not os.path.isfile(f):
            sys.exit(f'Not found: {f}')
    os.makedirs(os.path.join(HERE, 'songs'), exist_ok=True)
    os.makedirs(os.path.join(HERE, 'covers'), exist_ok=True)
    aext = os.path.splitext(audio)[1].lower()
    adst = os.path.join(HERE, 'songs', a.name + aext)
    if os.path.abspath(audio) != adst:
        sh.copyfile(audio, adst)
    rel = []
    for i, c in enumerate(covers):
        name = a.name + ('' if i == 0 else f'_{i + 1}') + os.path.splitext(c)[1].lower()
        dst = os.path.join(HERE, 'covers', name)
        if os.path.abspath(c) != dst:
            sh.copyfile(c, dst)
        rel.append('covers/' + name)
    path = os.path.join(HERE, 'tracks.json')
    tracks = load_tracks()
    tracks[a.name] = dict(title=a.title or a.name.replace('_', ' '), artist=a.artist,
                          cover=rel[0], covers=rel, audio='songs/' + a.name)
    json.dump(tracks, open(path, 'w'), indent=2, ensure_ascii=False)
    print(f'Added "{tracks[a.name]["title"]}". Play it with:  python3 play.py {a.name}')


def list_tracks(tracks):
    print('\nTracks:')
    for k, m in tracks.items():
        ok = find_audio(m['audio']) and all(os.path.isfile(os.path.join(HERE, c)) for c in covers_of(m))
        print(f'  {k:<18} {m["title"]} · {m.get("artist", "")}{"" if ok else "   (missing song or cover)"}')
    print('\nPlay:  python3 play.py <name>\nAdd:   python3 play.py add <name> --audio song.mp3 --cover cover1.png [cover2.png ...] --title "..." --artist "..."\n')


CTRL = os.path.join(HERE, '.cache', 'control')        # the app writes "play <name>" here
PIDF = os.path.join(HERE, '.cache', 'player.pid')


def load_tracks():
    path = os.path.join(HERE, 'tracks.json')
    return json.load(open(path)) if os.path.isfile(path) else {}


def player_running():
    """Is a terminal player open right now? (Used by the app to switch it instead of opening a new one.)"""
    try:
        pid = int(open(PIDF).read().strip())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def read_control():
    try:
        cmd = open(CTRL).read().strip()
        os.remove(CTRL)
        return cmd
    except FileNotFoundError:
        return None


def centred(msg, size):
    return '\x1b[0m\x1b[2J\x1b[%d;%dH\x1b[38;2;232;200;160m%s\x1b[0m' % (size.lines // 2, max(1, (size.columns - len(msg)) // 2), msg)


def draw_menu(order, tracks, sel, current, size):
    """A song list drawn over the picture."""
    w = min(56, size.columns - 4)
    show = min(len(order), size.lines - 8)
    first = max(0, min(sel - show // 2, len(order) - show))
    top = max(1, (size.lines - show - 4) // 2)
    left = max(1, (size.columns - w) // 2)
    box = '\x1b[48;2;18;16;14m\x1b[38;2;232;200;160m'
    out = ['\x1b[%d;%dH%s%s' % (top, left, box, ('  Songs   ↑/↓ choose · enter play · s close').ljust(w)[:w])]
    out.append('\x1b[%d;%dH%s%s' % (top + 1, left, box, ' ' * w))
    for r, k in enumerate(order[first:first + show]):
        m = tracks[k]
        mark = '▶ ' if k == current else '  '
        text = f'{mark}{first + r + 1:>2}. {m["title"]} · {m.get("artist", "")}'.ljust(w)[:w]
        style = '\x1b[48;2;200;40;35m\x1b[38;2;255;245;235m' if first + r == sel else box
        out.append('\x1b[%d;%dH%s%s' % (top + 2 + r, left, style, text))
    out.append('\x1b[%d;%dH%s%s\x1b[0m' % (top + 2 + show, left, box, ' ' * w))
    return ''.join(out)


def play_track(key, ui, args, fd):
    """Play one song in this terminal. Returns ('quit',) | ('next',) | ('prev',) | ('goto', name)."""
    tracks = load_tracks()
    meta = tracks[key]
    images = [os.path.join(HERE, c) for c in covers_of(meta)]
    audio = os.path.expanduser(args.audio) if args.audio and ui['first'] else find_audio(meta['audio'])
    ui['first'] = False
    size = shutil.get_terminal_size()
    if not audio or not os.path.isfile(audio) or not all(os.path.isfile(p) for p in images):
        sys.stdout.write(centred(f'"{meta["title"]}" is missing its song or cover. Skipping…', size))
        sys.stdout.flush()
        time.sleep(1.5)
        return ('next',)
    sys.stdout.write(centred(f'Loading {meta["title"]} · {meta.get("artist", "")}…', size))
    sys.stdout.flush()
    an = analyse(audio)
    ci = 0

    def load_image(i, t_now):
        c = Cover(images[i], style_for_image(meta, images[i], i))
        if t_now > 0:                       # switching mid-song: quick reveal of the new picture
            c.born, c.intro = t_now, 1.2
        return c

    def launch(pos):
        return subprocess.Popen(['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', '-ss', '%.2f' % pos, audio],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(p):
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(1)
            except subprocess.TimeoutExpired:
                p.kill()

    cover = load_image(0, 0)
    player = launch(0)
    start, paused_at, paused_total = time.monotonic(), None, 0.0
    e = dict(level=0, bass=0, flux=0, dt=0)
    levels = [0.0] * 14
    last = time.monotonic()
    menu, order, sel = False, list(tracks), 0
    next_poll = 0.0
    sys.stdout.write('\x1b[0m\x1b[2J')
    try:
        while True:
            now = time.monotonic()
            paused = paused_at is not None
            t = (paused_at if paused else now) - start - paused_total
            if player.poll() is not None and not paused:
                return ('next',)                       # song finished: carry on with the next one
            if now > next_poll:
                next_poll = now + 0.25
                cmd = read_control()
                if cmd and cmd.startswith('play '):
                    return ('goto', cmd[5:].strip())
            i = min(len(an['rms']) - 1, int(t * an['fps']))
            k = 0.0 if paused else 1.0
            e['level'] = max(an['rms'][i] * k, e['level'] * 0.9)
            e['bass'] = max(an['bass'][i] * k, e['bass'] * 0.88)
            e['flux'] = an['flux'][i] * k
            e['dt'] = 0 if paused else now - last
            last = now
            if int(now * 12) != int((now - e['dt']) * 12) or not e['dt']:
                levels = levels[1:] + [e['level']]

            size = shutil.get_terminal_size()
            if cover.fit(size.columns, size.lines - 1, ui['fill']):
                sys.stdout.write('\x1b[0m\x1b[2J')
            w, h = cover.size
            chars, fg, bg = cover.frame(t, e, ui['bg'])
            frame = to_ansi(chars, fg, bg, ui['bg'], (size.columns - w) // 2, max(0, (size.lines - 1 - h) // 2))
            img_tag = f'  [{ci + 1}/{len(images)}]' if len(images) > 1 else ''
            out = frame + '\x1b[%d;1H' % size.lines + status(meta, t, an['dur'], paused, levels, size.columns, img_tag, ui['fill'])
            if menu:
                out += draw_menu(order, tracks, sel, key, size)
            sys.stdout.write(out)
            sys.stdout.flush()

            wait = max(0.0, 1 / args.fps - (time.monotonic() - now))
            if not select.select([sys.stdin], [], [], wait)[0]:
                continue
            key_in = os.read(fd, 8)
            if menu:                                   # keys while the song list is open
                if key_in == b'\x1b[A':
                    sel = (sel - 1) % len(order)
                elif key_in == b'\x1b[B':
                    sel = (sel + 1) % len(order)
                elif key_in in (b'\r', b'\n'):
                    if order[sel] != key:
                        return ('goto', order[sel])
                    menu = False
                elif key_in in (b's', b'S', b'\x1b'):
                    menu = False
                    sys.stdout.write('\x1b[0m\x1b[2J')
                elif key_in in (b'q', b'Q'):
                    return ('quit',)
                continue
            if key_in in (b'q', b'Q', b'\x1b'):
                return ('quit',)
            if key_in == b']':
                return ('next',)
            if key_in == b'[':
                return ('prev',)
            if key_in in (b's', b'S'):
                tracks, order = load_tracks(), list(load_tracks())
                menu, sel = True, order.index(key) if key in order else 0
                continue
            new = None
            if key_in in (b'n', b'N'):
                new = (ci + 1) % len(images)
            elif key_in in (b'p', b'P'):
                new = (ci - 1) % len(images)
            elif len(key_in) == 1 and key_in.isdigit() and 1 <= int(key_in) <= len(images):
                new = int(key_in) - 1
            if new is not None and new != ci:
                ci = new
                cover = load_image(ci, max(t, 0.01))
                sys.stdout.write('\x1b[0m\x1b[2J')
            if key_in == b'b':
                ui['bg'] = not ui['bg']
                sys.stdout.write('\x1b[0m\x1b[2J')
            if key_in == b'f':
                ui['fill'] = not ui['fill']
            if key_in == b' ':
                if paused:                       # resume from exactly where we stopped
                    player = launch(t)
                    paused_total += time.monotonic() - paused_at
                    paused_at = None
                else:                            # really stop the audio, remember the spot
                    stop(player)
                    paused_at = time.monotonic()
            if key_in in (b'\x1b[C', b'\x1b[D'):      # right / left arrow: seek 10 s
                jump = 10 if key_in == b'\x1b[C' else -10
                jump = max(-t, min(jump, an['dur'] - t - 1))
                start -= jump
                if not paused:
                    stop(player)
                    player = launch(t + jump)
    finally:
        stop(player)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'add':
        return add_track(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('track', nargs='?')
    ap.add_argument('--audio', help='path to the song file (overrides tracks.json)')
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--no-bg', action='store_true', help='letters only, no background colour')
    ap.add_argument('--fit', action='store_true', help='show the whole cover instead of filling the screen')
    ap.add_argument('--preview', help=argparse.SUPPRESS)
    ap.add_argument('--at', type=float, default=8, help=argparse.SUPPRESS)
    args = ap.parse_args()

    tracks = load_tracks()
    if not tracks:
        sys.exit('No songs yet. Open the app (python3 studio.py) or run:\n'
                 '  python3 play.py add <name> --audio song.mp3 --cover cover.png --title "..." --artist "..."')
    if not args.track:
        return list_tracks(tracks)
    if args.track not in tracks:
        sys.exit(f'No track "{args.track}" in tracks.json. Have: {", ".join(tracks)}')
    if args.preview:
        meta = tracks[args.track]
        cp = os.path.join(HERE, covers_of(meta)[0])
        audio = os.path.expanduser(args.audio) if args.audio else find_audio(meta['audio'])
        preview(Cover(cp, style_of(meta, cp)), analyse(audio) if audio else None, args.at, 150, 60, not args.no_bg, args.preview)
        return

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    os.makedirs(os.path.dirname(PIDF), exist_ok=True)
    open(PIDF, 'w').write(str(os.getpid()))
    read_control()                                     # drop any stale command
    ui = dict(bg=not args.no_bg, fill=not args.fit, first=True)
    key = args.track
    sys.stdout.write('\x1b[?1049h\x1b[?25l\x1b[2J')
    try:
        tty.setcbreak(fd)
        while True:
            act = play_track(key, ui, args, fd)
            order = list(load_tracks())
            if act[0] == 'quit' or not order:
                break
            pos = order.index(key) if key in order else -1
            if act[0] == 'goto' and act[1] in order:
                key = act[1]
            elif act[0] == 'prev':
                key = order[(pos - 1) % len(order)]
            else:
                key = order[(pos + 1) % len(order)]
    except KeyboardInterrupt:
        pass
    finally:
        if player_running() == os.getpid():
            os.remove(PIDF)
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write('\x1b[0m\x1b[?25h\x1b[?1049l')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
