#!/usr/bin/env python3
"""ASCII Studio: add or remove songs with their covers, preview the moving ASCII art, play it.

Each song can have several cover images; switch between them here or with n/p in the terminal.
Runs fully offline. Double-click "ASCII Studio.app" or run:  python3 studio.py
"""
import json, os, queue, re, shlex, shutil, subprocess, sys, threading, time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageTk

import play
from play import HERE, Cover, analyse, find_audio, derive_style, style_of, covers_of, style_for_image, DEFAULT_STYLE, RAMP, BUBBLES

TRACKS = os.path.join(HERE, 'tracks.json')
AUDIO_TYPES = [('Audio', '*.mp3 *.m4a *.wav *.flac *.aac *.aiff *.aif *.ogg'), ('All files', '*.*')]
IMAGE_TYPES = [('Images', '*.png *.jpg *.jpeg *.webp *.bmp *.gif'), ('All files', '*.*')]
BG, CARD, LINE, INK, MUTE = '#121110', '#1c1a18', '#2e2a27', '#f0eadf', '#a59d90'
FONT = ('Helvetica Neue', 13)

# ---------- glyph atlas: draws terminal-style letters fast with numpy ----------
CW, CH = 7, 15
_font = ImageFont.truetype('/System/Library/Fonts/Menlo.ttc', 12)
GLYPHS = list(RAMP) + list(BUBBLES)
C2I = {c: i for i, c in enumerate(GLYPHS)}
ATLAS = np.zeros((len(GLYPHS), CH, CW), np.float32)
for i, c in enumerate(GLYPHS):
    g = Image.new('L', (CW, CH), 0)
    ImageDraw.Draw(g).text((0, 0), c, font=_font, fill=255)
    ATLAS[i] = np.asarray(g, np.float32) / 255


def compose(chars, fg, bg):
    h, w = chars.shape
    u, inv = np.unique(chars, return_inverse=True)
    ids = np.array([C2I.get(c, 0) for c in u])[inv.reshape(-1)].reshape(h, w)
    m = ATLAS[ids].transpose(0, 2, 1, 3).reshape(h * CH, w * CW)[..., None]
    up = lambda a: np.repeat(np.repeat(a, CH, 0), CW, 1)
    b = up(bg)
    return Image.fromarray((b + (up(fg) - b) * m).astype(np.uint8))


# ---------- audio that can truly pause and seek ----------
class Audio:
    def __init__(self):
        self.proc, self.path, self.base, self.t0, self.dur = None, None, 0.0, None, 0.0

    def load(self, path, dur):
        self.stop()
        self.path, self.dur = path, dur

    @property
    def playing(self):
        return self.t0 is not None

    def pos(self):
        return self.base + (time.monotonic() - self.t0 if self.t0 else 0)

    def play(self):
        if self.playing or not self.path:
            return
        self.proc = subprocess.Popen(['ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet', '-ss', '%.2f' % self.base, self.path],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.t0 = time.monotonic()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def pause(self):
        if self.playing:
            self.base = self.pos()
            self._kill()
            self.t0 = None

    def seek(self, s):
        was = self.playing
        self.pause()
        self.base = max(0.0, min(s, max(0.0, self.dur - 0.5)))
        if was:
            self.play()

    def stop(self):
        self.pause()
        self.base = 0.0

    def finished(self):
        if self.playing and self.proc and self.proc.poll() is not None:
            self.t0, self.base, self.proc = None, 0.0, None
            return True
        return False


def slug(s):
    return re.sub(r'[^a-z0-9]+', '_', s.lower()).strip('_') or 'song'


def fmt(s):
    s = max(0, int(s))
    return '%d:%02d' % (s // 60, s % 60)


class Studio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('ASCII Studio')
        self.geometry('1240x800')
        self.minsize(980, 640)
        self.configure(bg=BG)
        self.tracks = json.load(open(TRACKS)) if os.path.isfile(TRACKS) else {}
        self.audio = Audio()
        self.key = self.cover = self.an = None
        self.ci, self.img_thumbs = 0, []
        self.jobs = queue.Queue()          # results from the background build thread
        self.thumbs, self.photo, self.idle0 = {}, None, time.monotonic()
        self.e = dict(level=0, bass=0, flux=0, dt=0)
        self.last = time.monotonic()
        self.letters_only = tk.BooleanVar(value=False)
        self.seeking = False
        self._save_job = None
        self._styles()
        self._build()
        self.refresh_list()
        if self.tracks:
            self.select(next(iter(self.tracks)))
        self.protocol('WM_DELETE_WINDOW', self.quit_app)
        self.bind('<space>', lambda e: self.toggle() if not isinstance(e.widget, (tk.Entry, ttk.Entry)) else None)
        self.after(30, self.tick)

    # ---------- look ----------
    def _styles(self):
        s = ttk.Style(self)
        s.theme_use('clam')
        s.configure('.', background=BG, foreground=INK, fieldbackground=CARD, bordercolor=LINE, lightcolor=CARD,
                    darkcolor=CARD, troughcolor=LINE, font=FONT, focuscolor=LINE)
        s.configure('TButton', background=CARD, padding=(12, 7), relief='flat')
        s.map('TButton', background=[('active', '#2a2623'), ('disabled', BG)], foreground=[('disabled', '#5a544c')])
        s.configure('Accent.TButton', background='#d2402f', foreground='#1a0f0a', font=(FONT[0], 13, 'bold'))
        s.map('Accent.TButton', background=[('active', '#e25a48')])
        s.configure('Treeview', background=CARD, fieldbackground=CARD, foreground=INK, rowheight=64, borderwidth=0)
        s.map('Treeview', background=[('selected', '#33231f')], foreground=[('selected', INK)])
        s.layout('Treeview', [('Treeview.treearea', {'sticky': 'nswe'})])
        s.configure('Mute.TLabel', foreground=MUTE, font=(FONT[0], 12))
        s.configure('H.TLabel', font=('Georgia', 24))
        s.configure('S.TLabel', font=(FONT[0], 13, 'bold'))
        s.configure('TCheckbutton', background=BG)
        s.map('TCheckbutton', background=[('active', BG)])
        s.configure('TEntry', fieldbackground=CARD, foreground=INK, insertcolor=INK, padding=6)
        s.configure('Horizontal.TScale', background=BG, troughcolor=LINE)

    def _build(self):
        # left: library
        left = ttk.Frame(self, padding=(18, 18, 10, 18))
        left.pack(side='left', fill='y')
        ttk.Label(left, text='ASCII Studio', style='H.TLabel').pack(anchor='w')
        ttk.Label(left, text='Your songs, drawn in letters', style='Mute.TLabel').pack(anchor='w', pady=(0, 12))
        self.tree = ttk.Treeview(left, show='tree', selectmode='browse', height=8)
        self.tree.column('#0', width=270)
        self.tree.pack(fill='y', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.tree.selection() and self.select(self.tree.selection()[0]))
        row = ttk.Frame(left)
        row.pack(fill='x', pady=(12, 0))
        ttk.Button(row, text='+  Add song', style='Accent.TButton', command=self.add_dialog).pack(side='left', expand=True, fill='x')
        self.rm_btn = ttk.Button(row, text='Remove', command=self.remove)
        self.rm_btn.pack(side='left', padx=(8, 0))

        # right: details and look
        right = ttk.Frame(self, padding=(10, 18, 18, 18), width=290)
        right.pack(side='right', fill='y')
        right.pack_propagate(False)
        ttk.Label(right, text='Song', style='S.TLabel').pack(anchor='w')
        self.v_title, self.v_artist = tk.StringVar(), tk.StringVar()
        for lbl, var in (('Title', self.v_title), ('Artist', self.v_artist)):
            ttk.Label(right, text=lbl, style='Mute.TLabel').pack(anchor='w', pady=(8, 2))
            en = ttk.Entry(right, textvariable=var)
            en.pack(fill='x')
            en.bind('<FocusOut>', lambda e: self.save_meta())
            en.bind('<Return>', lambda e: (self.save_meta(), self.focus()))
        self.l_audio = ttk.Label(right, text='', style='Mute.TLabel', wraplength=250)
        self.l_audio.pack(anchor='w', pady=(12, 2))
        ttk.Button(right, text='Change song file…', command=self.change_audio).pack(fill='x')
        self.l_cover = ttk.Label(right, text='Images', style='S.TLabel')
        self.l_cover.pack(anchor='w', pady=(18, 0))
        ttk.Label(right, text='Click one to show it. In the terminal: n / p or 1-9.', style='Mute.TLabel', wraplength=250).pack(anchor='w')
        self.strip = tk.Frame(right, bg=BG)
        self.strip.pack(fill='x', pady=(6, 6))
        irow = ttk.Frame(right)
        irow.pack(fill='x')
        ttk.Button(irow, text='Add images…', command=self.add_images).pack(side='left', expand=True, fill='x')
        self.rm_img = ttk.Button(irow, text='Remove image', command=self.remove_image)
        self.rm_img.pack(side='left', padx=(6, 0))

        ttk.Label(right, text='Look', style='S.TLabel').pack(anchor='w', pady=(18, 0))
        ttk.Label(right, text='Built from the cover. Tweak it if you like.', style='Mute.TLabel').pack(anchor='w')
        self.sl = {}
        for k, lbl in (('sway', 'Sway with the bass'), ('pulse', 'Glow with loudness'), ('sparkle', 'Letter sparkle')):
            ttk.Label(right, text=lbl, style='Mute.TLabel').pack(anchor='w', pady=(8, 0))
            v = tk.DoubleVar(value=1.0)
            ttk.Scale(right, from_=0, to=2.5, variable=v, command=lambda _=None: self.style_changed()).pack(fill='x')
            self.sl[k] = v
        self.v_bub, self.v_glint = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        ttk.Checkbutton(right, text='Bubbles on the beat', variable=self.v_bub, command=self.style_changed).pack(anchor='w', pady=(10, 0))
        ttk.Checkbutton(right, text='Light sweep across the top', variable=self.v_glint, command=self.style_changed).pack(anchor='w')
        ttk.Checkbutton(right, text='Letters only (no background)', variable=self.letters_only).pack(anchor='w')
        acc = ttk.Frame(right)
        acc.pack(fill='x', pady=(10, 0))
        ttk.Label(acc, text='Glow colour', style='Mute.TLabel').pack(side='left')
        self.swatch = tk.Label(acc, width=3, bg='#c81e19', relief='flat', cursor='hand2')
        self.swatch.pack(side='left', padx=8)
        self.swatch.bind('<Button-1>', lambda e: self.pick_accent())
        ttk.Button(right, text='Rebuild look from cover', command=self.rebuild_style).pack(fill='x', pady=(12, 0))

        # centre: the picture and transport
        mid = ttk.Frame(self, padding=(6, 18, 6, 12))
        mid.pack(side='left', fill='both', expand=True)
        self.view = tk.Label(mid, bg='#000000', bd=0, highlightthickness=0)
        self.view.pack(fill='both', expand=True)
        tr = ttk.Frame(mid)
        tr.pack(fill='x', pady=(12, 0))
        self.b_play = ttk.Button(tr, text='▶  Play', style='Accent.TButton', command=self.toggle, width=10)
        self.b_play.pack(side='left')
        self.l_time = ttk.Label(tr, text='0:00 / 0:00', style='Mute.TLabel', width=12)
        self.l_time.pack(side='left', padx=10)
        self.v_pos = tk.DoubleVar()
        self.seek = ttk.Scale(tr, from_=0, to=1, variable=self.v_pos)
        self.seek.pack(side='left', fill='x', expand=True)
        self.seek.bind('<ButtonPress-1>', lambda e: setattr(self, 'seeking', True))
        self.seek.bind('<ButtonRelease-1>', self.seek_done)
        ttk.Button(tr, text='Play in Terminal', command=self.open_terminal).pack(side='left', padx=(10, 0))
        self.status = ttk.Label(mid, text='', style='Mute.TLabel')
        self.status.pack(anchor='w', pady=(8, 0))

    # ---------- library ----------
    def save_tracks(self):
        json.dump(self.tracks, open(TRACKS, 'w'), indent=2, ensure_ascii=False)

    def thumb(self, key):
        try:
            im = Image.open(os.path.join(HERE, covers_of(self.tracks[key])[0])).convert('RGB').resize((52, 52), Image.LANCZOS)
            self.thumbs[key] = ImageTk.PhotoImage(im)
        except Exception:
            self.thumbs[key] = ''
        return self.thumbs[key]

    def refresh_list(self):
        self.tree.delete(*self.tree.get_children())
        for k, m in self.tracks.items():
            ok = find_audio(m['audio']) and all(os.path.isfile(os.path.join(HERE, c)) for c in covers_of(m))
            n = len(covers_of(m))
            label = f'  {m["title"]}\n  {m.get("artist", "")}' + (f'  · {n} images' if n > 1 else '') + ('' if ok else '  · missing file')
            self.tree.insert('', 'end', iid=k, text=label, image=self.thumb(k))
        if self.key in self.tracks:
            self.tree.selection_set(self.key)
        self.rm_btn.state(['!disabled'] if self.tracks else ['disabled'])
        if not self.tracks:
            self.set_status('Add your first song: pick its audio file and cover image.')

    def set_status(self, s):
        self.status.config(text=s)

    def select(self, key):
        if key == self.key and self.cover:
            return
        self.audio.stop()
        self.key, self.an, self.ci = key, None, 0
        m = self.tracks[key]
        cp = os.path.join(HERE, covers_of(m)[0])
        self.v_title.set(m['title'])
        self.v_artist.set(m.get('artist', ''))
        ap = find_audio(m['audio'])
        self.l_audio.config(text='Song: ' + (os.path.basename(ap) if ap else 'missing'))
        self.draw_strip()
        if not os.path.isfile(cp):
            self.cover = None
            self.set_status('Cover image missing. Remove it and add the image again.')
            return
        st = style_of(m, cp)
        if 'style' not in m:
            m['style'] = st
            self.save_tracks()
        self.load_style_controls(st)
        self.cover = Cover(cp, st)
        self.idle0 = time.monotonic()
        self.tree.selection_set(key)
        if ap:
            self.build(key, ap)
        else:
            self.set_status('Song file missing. Use "Change song file…".')

    def build(self, key, ap):
        self.set_status('Building: listening to the song…')
        self.b_play.state(['disabled'])

        def work():
            try:
                an = analyse(ap)
                self.jobs.put(lambda: self.built(key, ap, an))
            except Exception as ex:
                msg = f'Could not read the song: {ex}'
                self.jobs.put(lambda: self.set_status(msg))
        threading.Thread(target=work, daemon=True).start()

    def built(self, key, ap, an):
        if key != self.key:
            return
        self.an = an
        self.audio.load(ap, an['dur'])
        self.seek.config(to=an['dur'])
        self.b_play.state(['!disabled'])
        self.set_status(f'Ready · {fmt(an["dur"])} · space plays and pauses')

    # ---------- add / remove / change ----------
    def add_dialog(self):
        d = tk.Toplevel(self)
        d.title('Add song')
        d.configure(bg=BG)
        d.transient(self)
        d.resizable(False, False)
        f = ttk.Frame(d, padding=20)
        f.pack(fill='both')
        v = dict(title=tk.StringVar(), artist=tk.StringVar(), audio=tk.StringVar(), cover=tk.StringVar())
        ttk.Label(f, text='Add a song', style='H.TLabel').grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))
        prev = tk.Label(f, bg=CARD, width=22, height=10, text='No cover yet', fg=MUTE)
        prev.grid(row=1, column=1, rowspan=8, padx=(18, 0), sticky='n')
        r = 1
        for k, lbl in (('title', 'Title'), ('artist', 'Artist')):
            ttk.Label(f, text=lbl, style='Mute.TLabel').grid(row=r, column=0, sticky='w')
            ttk.Entry(f, textvariable=v[k], width=34).grid(row=r + 1, column=0, sticky='we', pady=(2, 8))
            r += 2
        la = ttk.Label(f, text='No song chosen', style='Mute.TLabel', wraplength=300)
        lc = ttk.Label(f, text='No cover chosen', style='Mute.TLabel', wraplength=300)
        add = ttk.Button(f, text='Add and build', style='Accent.TButton')

        def check():
            add.state(['!disabled'] if v['audio'].get() and v['cover'].get() else ['disabled'])

        def pick_audio():
            p = filedialog.askopenfilename(parent=d, title='Choose the song', filetypes=AUDIO_TYPES)
            if p:
                v['audio'].set(p)
                la.config(text=os.path.basename(p))
                if not v['title'].get():
                    v['title'].set(os.path.splitext(os.path.basename(p))[0].replace('_', ' '))
            check()

        picked = []

        def pick_cover():
            ps = filedialog.askopenfilenames(parent=d, title='Choose one or more cover images', filetypes=IMAGE_TYPES)
            if ps:
                try:
                    im = ImageTk.PhotoImage(Image.open(ps[0]).convert('RGB').resize((180, 180), Image.LANCZOS))
                except Exception:
                    messagebox.showerror('Cover', 'The first file is not an image I can read.', parent=d)
                    return
                picked[:] = list(ps)
                prev.config(image=im, width=180, height=180, text='')
                prev.image = im
                v['cover'].set(ps[0])
                lc.config(text=os.path.basename(ps[0]) + (f'  + {len(ps) - 1} more' if len(ps) > 1 else ''))
            check()

        ttk.Button(f, text='Choose song file…', command=pick_audio).grid(row=r, column=0, sticky='we')
        la.grid(row=r + 1, column=0, sticky='w', pady=(2, 8))
        ttk.Button(f, text='Choose cover image(s)…', command=pick_cover).grid(row=r + 2, column=0, sticky='we')
        lc.grid(row=r + 3, column=0, sticky='w', pady=(2, 14))

        def do_add():
            title = v['title'].get().strip() or 'Untitled'
            key, n = slug(title), 2
            while key in self.tracks:
                key, n = f'{slug(title)}_{n}', n + 1
            a_ext = os.path.splitext(v['audio'].get())[1].lower() or '.mp3'
            a_dst = os.path.join(HERE, 'songs', key + a_ext)
            os.makedirs(os.path.dirname(a_dst), exist_ok=True)
            if os.path.abspath(v['audio'].get()) != a_dst:
                shutil.copyfile(v['audio'].get(), a_dst)
            rel = [self.copy_image(key, p) for p in picked]
            self.tracks[key] = dict(title=title, artist=v['artist'].get().strip(), cover=rel[0], covers=rel,
                                    audio=f'songs/{key}', style=derive_style(os.path.join(HERE, rel[0])))
            self.save_tracks()
            d.destroy()
            self.key = None
            self.refresh_list()
            self.select(key)

        add.config(command=do_add)
        add.grid(row=r + 4, column=0, sticky='we')
        check()
        d.grab_set()

    def remove(self):
        if not self.key:
            return
        m = self.tracks[self.key]
        if not messagebox.askyesno('Remove song', f'Remove "{m["title"]}"?\n\nIts song and cover copies in the project folder are deleted too.', parent=self):
            return
        self.audio.stop()
        others = [t for k, t in self.tracks.items() if k != self.key]
        used = {find_audio(t['audio']) for t in others} | {os.path.join(HERE, c) for t in others for c in covers_of(t)}
        for p in [find_audio(m['audio'])] + [os.path.join(HERE, c) for c in covers_of(m)]:
            if p and os.path.isfile(p) and os.path.abspath(p).startswith(HERE + os.sep) and p not in used:
                os.remove(p)
        del self.tracks[self.key]
        self.save_tracks()
        self.key = self.cover = self.an = None
        self.view.config(image='')
        self.refresh_list()
        if self.tracks:
            self.select(next(iter(self.tracks)))

    def copy_image(self, key, src):
        """Copy an image into covers/ under a free name and return its relative path."""
        os.makedirs(os.path.join(HERE, 'covers'), exist_ok=True)
        ext, n = os.path.splitext(src)[1].lower() or '.png', 1
        while True:
            name = key + ('' if n == 1 else f'_{n}') + ext
            dst = os.path.join(HERE, 'covers', name)
            if os.path.abspath(src) == dst or not os.path.exists(dst):
                break
            n += 1
        if os.path.abspath(src) != dst:
            shutil.copyfile(src, dst)
        return 'covers/' + name

    def change_audio(self):
        if not self.key:
            return
        src = filedialog.askopenfilename(parent=self, title='Choose the song', filetypes=AUDIO_TYPES)
        if not src:
            return
        m = self.tracks[self.key]
        dst = os.path.join(HERE, 'songs', self.key + os.path.splitext(src)[1].lower())
        old = find_audio(m['audio'])
        self.audio.stop()
        if old and os.path.isfile(old) and os.path.abspath(old) != dst and os.path.abspath(old).startswith(HERE + os.sep):
            os.remove(old)
        if os.path.abspath(src) != dst:
            shutil.copyfile(src, dst)
        m['audio'] = f'songs/{self.key}'
        self.save_tracks()
        k, self.key = self.key, None
        self.refresh_list()
        self.select(k)

    def set_covers(self, rel):
        m = self.tracks[self.key]
        m['covers'], m['cover'] = rel, rel[0]
        self.save_tracks()
        self.refresh_list()
        self.draw_strip()

    def add_images(self):
        if not self.key:
            return
        ps = filedialog.askopenfilenames(parent=self, title='Add cover images', filetypes=IMAGE_TYPES)
        good = []
        for p in ps:
            try:
                Image.open(p).verify()
                good.append(p)
            except Exception:
                messagebox.showerror('Image', f'Skipped {os.path.basename(p)}: not an image I can read.', parent=self)
        if good:
            rel = covers_of(self.tracks[self.key]) + [self.copy_image(self.key, p) for p in good]
            self.set_covers(rel)
            self.show_image(len(rel) - len(good))
            self.set_status(f'Added {len(good)} image{"s" if len(good) > 1 else ""}.')

    def remove_image(self):
        if not self.key:
            return
        rel = covers_of(self.tracks[self.key])
        if len(rel) < 2:
            messagebox.showinfo('Images', 'A song needs at least one image. Add another before removing this one.', parent=self)
            return
        gone = rel.pop(self.ci)
        if not messagebox.askyesno('Remove image', f'Remove image {self.ci + 1} ({os.path.basename(gone)}) from this song?', parent=self):
            return
        p = os.path.join(HERE, gone)
        if os.path.isfile(p) and not any(gone in covers_of(t) for k, t in self.tracks.items() if k != self.key):
            os.remove(p)
        if self.ci == 0:                       # the first image sets the look: rebuild it from the new first image
            self.tracks[self.key]['style'] = {**derive_style(os.path.join(HERE, rel[0])),
                                             **{k: self.tracks[self.key]['style'][k] for k in ('sway', 'pulse', 'sparkle', 'bubbles', 'glint')}}
        self.set_covers(rel)
        self.show_image(min(self.ci, len(rel) - 1))

    def draw_strip(self):
        for w in self.strip.winfo_children():
            w.destroy()
        self.img_thumbs = []
        if not self.key:
            return
        rel = covers_of(self.tracks[self.key])
        for i, c in enumerate(rel):
            try:
                ph = ImageTk.PhotoImage(Image.open(os.path.join(HERE, c)).convert('RGB').resize((52, 52), Image.LANCZOS))
            except Exception:
                ph = None
            self.img_thumbs.append(ph)
            b = tk.Label(self.strip, image=ph, text='' if ph else '?', bg=BG, bd=0, cursor='hand2',
                         highlightthickness=3, highlightbackground=self.swatch.cget('bg') if i == self.ci else BG)
            b.grid(row=i // 4, column=i % 4, padx=2, pady=2)
            b.bind('<Button-1>', lambda e, i=i: self.show_image(i))
        self.l_cover.config(text=f'Images ({len(rel)})')
        self.rm_img.state(['!disabled'] if len(rel) > 1 else ['disabled'])

    def show_image(self, i):
        if not self.key:
            return
        m = self.tracks[self.key]
        rel = covers_of(m)
        self.ci = max(0, min(i, len(rel) - 1))
        path = os.path.join(HERE, rel[self.ci])
        self.cover = Cover(path, style_for_image(m, path, self.ci))
        if self.audio.playing or self.audio.base > 0:
            self.cover.born, self.cover.intro = max(0.01, self.audio.pos()), 1.2
        else:
            self.idle0 = time.monotonic()
        self.draw_strip()

    def save_meta(self):
        if not self.key:
            return
        m = self.tracks[self.key]
        t, a = self.v_title.get().strip() or m['title'], self.v_artist.get().strip()
        if (t, a) != (m['title'], m.get('artist', '')):
            m['title'], m['artist'] = t, a
            self.save_tracks()
            self.refresh_list()

    # ---------- look controls ----------
    def load_style_controls(self, st):
        self._loading = True
        for k in self.sl:
            self.sl[k].set(st.get(k, 1.0))
        self.v_bub.set(st.get('bubbles', True))
        self.v_glint.set(st.get('glint', True))
        self.set_accent(st.get('accent', DEFAULT_STYLE['accent']))
        self._loading = False

    def set_accent(self, rgb):
        hx = '#%02x%02x%02x' % tuple(int(c) for c in rgb)
        self.swatch.config(bg=hx)
        btn = '#%02x%02x%02x' % tuple(int(min(255, c * 0.7 + 255 * 0.3)) for c in rgb)   # lifted so dark text reads
        ttk.Style(self).configure('Accent.TButton', background=btn, foreground='#140d08')

    def style_changed(self):
        if getattr(self, '_loading', False) or not self.key or not self.cover:
            return
        st = self.cover.st
        for k, v in self.sl.items():
            st[k] = round(v.get(), 2)
        st['bubbles'], st['glint'] = self.v_bub.get(), self.v_glint.get()
        ts = self.tracks[self.key].setdefault('style', dict(DEFAULT_STYLE))
        for k in ('sway', 'pulse', 'sparkle', 'bubbles', 'glint', 'accent'):
            ts[k] = st[k]
        if self._save_job:
            self.after_cancel(self._save_job)
        self._save_job = self.after(400, self.save_tracks)

    def pick_accent(self):
        if not self.cover:
            return
        c = colorchooser.askcolor(color=self.swatch.cget('bg'), parent=self, title='Glow colour')
        if c and c[0]:
            self.cover.st['accent'] = [int(x) for x in c[0]]
            self.set_accent(self.cover.st['accent'])
            self.style_changed()
            self.draw_strip()

    def rebuild_style(self):
        if not self.key:
            return
        m = self.tracks[self.key]
        m['style'] = derive_style(os.path.join(HERE, covers_of(m)[0]))
        self.save_tracks()
        self.load_style_controls(m['style'])
        self.show_image(self.ci)
        self.set_status('Look rebuilt from the cover.')

    # ---------- playback ----------
    def toggle(self):
        if not self.an:
            return
        if self.audio.playing:
            self.audio.pause()
        else:
            self.audio.play()
        self.b_play.config(text='❚❚  Pause' if self.audio.playing else '▶  Play')

    def seek_done(self, _e):
        self.seeking = False
        self.audio.seek(self.v_pos.get())

    def open_terminal(self):
        if not self.key:
            return
        self.audio.pause()
        self.b_play.config(text='▶  Play')
        if play.player_running():                 # a player is already open: switch its song, no new window
            os.makedirs(os.path.dirname(play.CTRL), exist_ok=True)
            with open(play.CTRL, 'w') as f:
                f.write('play ' + self.key)
            self.set_status(f'Now playing "{self.tracks[self.key]["title"]}" in your open terminal player.')
            return
        cmd = f'cd {shlex.quote(HERE)} && {shlex.quote(sys.executable)} play.py {shlex.quote(self.key)}'
        esc = cmd.replace('\\', '\\\\').replace('"', '\\"')
        subprocess.run(['osascript', '-e', f'tell application "Terminal" to do script "{esc}"', '-e', 'tell application "Terminal" to activate'])

    # ---------- animation loop ----------
    def tick(self):
        self.after(33, self.tick)
        now = time.monotonic()
        dt, self.last = now - self.last, now
        while not self.jobs.empty():
            self.jobs.get_nowait()()
        if self.audio.finished():
            self.b_play.config(text='▶  Play')
        if not self.cover:
            return
        if self.an and self.audio.playing:
            t = self.audio.pos()
            i = min(len(self.an['rms']) - 1, int(t * self.an['fps']))
            self.e['level'] = max(self.an['rms'][i], self.e['level'] * 0.9)
            self.e['bass'] = max(self.an['bass'][i], self.e['bass'] * 0.88)
            self.e['flux'] = self.an['flux'][i]
            self.e['dt'] = dt
        else:
            t = self.audio.base if self.audio.base > 0 else now - self.idle0
            self.e.update(level=self.e['level'] * 0.92, bass=self.e['bass'] * 0.92, flux=0, dt=dt)
        if self.an:
            if not self.seeking:
                self.v_pos.set(self.audio.pos())
            self.l_time.config(text=f'{fmt(self.audio.pos())} / {fmt(self.an["dur"])}')
        W, H = max(200, self.view.winfo_width()), max(200, self.view.winfo_height())
        self.cover.fit(W // CW, H // CH)
        chars, fg, bg = self.cover.frame(t, self.e, not self.letters_only.get())
        if self.letters_only.get():
            bg = np.zeros_like(bg)
        self.photo = ImageTk.PhotoImage(compose(chars, fg, bg))
        self.view.config(image=self.photo)

    def quit_app(self):
        self.audio.stop()
        self.destroy()


if __name__ == '__main__':
    Studio().mainloop()
