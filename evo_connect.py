#!/usr/bin/env python3
"""Evo Connect — independent TI-84 Evo desktop client."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import evo_cli_v7 as codec

ROOT = Path(__file__).resolve().parent
CLI = ROOT / 'evo_cli_v7.py'
TYPES = {1:'List', 5:'Image', 8:'Type 8', 9:'Type 9', 12:'Window', 13:'Recall window', 14:'Table setup', 15:'Python'}


def decode_entries(text):
    rows = json.loads(text)['data']
    for row in rows:
        for k in ('tokName', 'dispName'):
            row[k] = bytes.fromhex(row[k]['hex'])
    return rows


def visible_name(row):
    return ''.join(f'\\u{ord(c):04x}' if 0xe000 <= ord(c) <= 0xf8ff else c for c in codec.display_name(row))


def file_stem(row):
    name = re.sub(r'[^A-Za-z0-9_-]', '_', visible_name(row)).strip('_')[:48] or 'variable'
    return f'{name}-t{row["type"]}-{row["tokName"].hex()}'


def copy_new(src, dst):
    with open(src, 'rb') as inp, open(dst, 'xb') as out:
        shutil.copyfileobj(inp, out)


class CLIError(RuntimeError):
    pass


class Client:
    def __init__(self, log=lambda msg: None, debug=True):
        self.log, self.debug = log, debug

    def run(self, *args):
        cmd = [sys.executable, '-u', str(CLI)] + (['--debug'] if self.debug else []) + list(map(str, args))
        self.log('$ ' + ' '.join(map(str, args)))
        # No shell, no root escalation, bounded timeout. GUI thread remains free.
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
        except subprocess.TimeoutExpired as exc:
            self.log('Transfer timed out. Reconnect device before retrying.')
            raise CLIError('Transfer timed out; state may be uncertain.') from exc
        if result.stderr:
            self.log(result.stderr.rstrip())
        if args[0] not in ('dir', 'info') and result.stdout:
            self.log(result.stdout.rstrip())
        if result.returncode:
            raise CLIError((result.stderr.strip().splitlines() or result.stdout.strip().splitlines() or ['CLI failed'])[-1])
        return result.stdout

    def directory(self):
        return decode_entries(self.run('dir'))

    def pull(self, row, dst):
        if Path(dst).exists():
            raise FileExistsError(dst)
        self.run('pull', codec.display_name(row), '--type', row['type'], '-o', dst)
        obj = codec.cbor_load(Path(dst).read_bytes())
        md = obj['metaData']
        if md['type'] != row['type'] or md['name'] not in (row['tokName'], row['tokName']+b'\0\0'):
            raise CLIError('Downloaded variable identity differs; original envelope retained.')
        return Path(dst)

    def backup(self, folder):
        folder = Path(folder)
        rows = self.directory()
        manifest = {'format': 1, 'variables': []}
        path = folder / 'manifest.json'
        for i, row in enumerate(rows, 1):
            dst = folder / f'{i:03d}-{file_stem(row)}.cbor'
            item = {'name': visible_name(row), 'type': row['type'], 'tokens': row['tokName'].hex(), 'directory_size': row['size']}
            try:
                self.log(f'Backup {i}/{len(rows)}: {item["name"]}')
                self.pull(row, dst)
                item.update(status='ok', file=dst.name, sha256=hashlib.sha256(dst.read_bytes()).hexdigest())
            except Exception as exc:
                item.update(status='failed', error=str(exc), files=[p.name for p in folder.glob(dst.name+'*')])
            manifest['variables'].append(item)
            path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
        if not path.exists():
            path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        return manifest


class App:
    def __init__(self, root):
        self.root = root
        self.root.title('Evo Connect  |  TI-84 Evo')
        self.root.geometry('1120x720')
        self.root.minsize(850, 560)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.events = queue.Queue()
        self.tmp = tempfile.TemporaryDirectory(prefix='evo-connect-')
        self.workspace = Path(self.tmp.name)
        self.rows = []
        self.busy = False
        self.buttons = []
        self.preview_file = None
        self.photo = None
        self.dirty = False
        self.debug = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='Connect a TI-84 Evo by USB, then select Refresh.')
        self.filter = tk.StringVar()
        self.editor_name = tk.StringVar(value='Untitled.py')
        self.build()
        self.filter.trace_add('write', lambda *_: self.render_rows())
        self.root.after(50, self.pump)

    def build(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TFrame', background='#f2f5f8')
        style.configure('TLabel', background='#f2f5f8', foreground='#223047')
        style.configure('Header.TLabel', font=('TkDefaultFont', 19, 'bold'))
        style.configure('Treeview', rowheight=27, font=('TkDefaultFont', 10))
        style.configure('Treeview.Heading', font=('TkDefaultFont', 10, 'bold'))
        style.configure('TButton', padding=(10, 6))
        style.configure('TNotebook.Tab', padding=(13, 8))
        top = ttk.Frame(self.root, padding=(18, 12)); top.pack(fill='x')
        ttk.Label(top, text='EVO CONNECT', style='Header.TLabel').pack(side='left')
        ttk.Label(top, text='v0.1  /  Independent Linux client').pack(side='left', padx=16)
        self.button(top, 'Refresh device', self.refresh).pack(side='right')
        self.button(top, 'Device info', self.info).pack(side='right', padx=6)
        toolbar = ttk.Frame(self.root, padding=(18, 0, 18, 9)); toolbar.pack(fill='x')
        for label, action in [('Download CBOR', self.download), ('Open selected', self.open_selected), ('Capture screen', self.screen), ('Back up all', self.backup), ('Open local file', self.open_local)]:
            self.button(toolbar, label, action).pack(side='left', padx=(0, 6))
        ttk.Checkbutton(toolbar, text='USB debug', variable=self.debug).pack(side='right')
        pane = ttk.Panedwindow(self.root, orient='horizontal'); pane.pack(fill='both', expand=True, padx=18, pady=(0, 8))
        left = ttk.Frame(pane, padding=8); right = ttk.Frame(pane, padding=8)
        pane.add(left, weight=2); pane.add(right, weight=3)
        ttk.Label(left, text='CALCULATOR VARIABLES', font=('TkDefaultFont', 10, 'bold')).pack(anchor='w', pady=(0, 7))
        search = ttk.Frame(left); search.pack(fill='x', pady=(0, 8))
        ttk.Label(search, text='Filter').pack(side='left', padx=(0, 8)); ttk.Entry(search, textvariable=self.filter).pack(side='left', fill='x', expand=True)
        table = ttk.Frame(left); table.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(table, columns=('name','type','size','mem'), show='headings', selectmode='browse')
        for key, label, width in [('name','Name',135),('type','Type',95),('size','Bytes',75),('mem','Mem flag',65)]:
            self.tree.heading(key, text=label); self.tree.column(key, width=width, minwidth=55, anchor='e' if key=='size' else 'w')
        bar = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview); self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y'); self.tree.pack(fill='both', expand=True)
        self.tree.bind('<Double-1>', lambda _: self.open_selected())
        self.count = ttk.Label(left, text='No directory loaded'); self.count.pack(anchor='w', pady=(7,0))
        self.tabs = ttk.Notebook(right); self.tabs.pack(fill='both', expand=True)
        edit = ttk.Frame(self.tabs, padding=8); view = ttk.Frame(self.tabs, padding=8); console = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(edit,text='Python editor'); self.tabs.add(view,text='Image / Screen'); self.tabs.add(console,text='Protocol console')
        self.edit_tab,self.view_tab,self.console_tab=edit,view,console
        et = ttk.Frame(edit); et.pack(fill='x', pady=(0,6))
        ttk.Label(et,textvariable=self.editor_name).pack(side='left')
        for label,action in [('Upload as new',self.upload),('Save .py',self.save_source),('New',self.new_source)]:
            self.button(et,label,action).pack(side='right',padx=(3,0))
        self.editor = self.textbox(edit, '#101c2b', '#e6edf5', editable=True)
        self.editor.tag_configure('keyword', foreground='#91c5ff'); self.editor.tag_configure('string', foreground='#9ee4b7'); self.editor.tag_configure('comment', foreground='#9caec2')
        self.editor.bind('<<Modified>>',self.modified)
        self.set_source('print("Hello from Linux!")\n','Untitled.py')
        vt = ttk.Frame(view); vt.pack(fill='x',pady=(0,8))
        self.image_label = ttk.Label(vt,text='No image loaded'); self.image_label.pack(side='left')
        self.button(vt,'Save PNG',self.save_image).pack(side='right')
        self.image_canvas = tk.Canvas(view,bg='#152132',highlightthickness=0); self.image_canvas.pack(fill='both',expand=True)
        self.image_canvas.bind('<Configure>', lambda _: self.redraw_image())
        ct = ttk.Frame(console); ct.pack(fill='x',pady=(0,6))
        ttk.Label(ct,text='USB transaction log').pack(side='left')
        self.button(ct,'Save log',self.save_log).pack(side='right')
        self.log_widget = self.textbox(console,'#101c2b','#c7e4d4',editable=False)
        ttk.Label(self.root,textvariable=self.status,padding=(18,8),wraplength=1050).pack(fill='x')

    def button(self, parent, label, action):
        b=ttk.Button(parent,text=label,command=action);self.buttons.append(b);return b

    def textbox(self,parent,bg,fg,editable):
        frame=ttk.Frame(parent);frame.pack(fill='both',expand=True)
        text=tk.Text(frame,bg=bg,fg=fg,insertbackground=fg,wrap='none',font=('DejaVu Sans Mono',11),undo=editable,padx=10,pady=8,relief='flat')
        sy=ttk.Scrollbar(frame,command=text.yview);sx=ttk.Scrollbar(frame,orient='horizontal',command=text.xview)
        text.configure(yscrollcommand=sy.set,xscrollcommand=sx.set);sy.pack(side='right',fill='y');sx.pack(side='bottom',fill='x');text.pack(fill='both',expand=True)
        if not editable:text.configure(state='disabled')
        return text

    def log(self,msg):
        self.log_widget.configure(state='normal');self.log_widget.insert('end',str(msg)+'\n');self.log_widget.see('end');self.log_widget.configure(state='disabled')

    def task(self,label,fn,done=None):
        if self.busy:return
        self.busy=True;self.status.set(label);debug=self.debug.get()
        for b in self.buttons:b.configure(state='disabled')
        self.editor.configure(state='disabled')
        def worker():
            try:
                c=Client(lambda m:self.events.put(('log',m)),debug)
                self.events.put(('done',fn(c),done,label))
            except Exception as exc:self.events.put(('error',str(exc),label))
        threading.Thread(target=worker,daemon=True).start()

    def pump(self):
        try:
            while True:
                ev=self.events.get_nowait()
                if ev[0]=='log':self.log(ev[1]);continue
                self.busy=False
                for b in self.buttons:b.configure(state='normal')
                self.editor.configure(state='normal')
                if ev[0]=='error':
                    self.status.set('Error: '+ev[1]);self.log('ERROR: '+ev[1]);self.tabs.select(self.console_tab)
                    messagebox.showerror('Evo Connect',ev[1],parent=self.root)
                else:
                    self.status.set('Completed: '+ev[3])
                    if ev[2]:
                        try:ev[2](ev[1])
                        except Exception as exc: self.status.set(str(exc));messagebox.showerror('Evo Connect',str(exc),parent=self.root)
        except queue.Empty:pass
        self.root.after(50,self.pump)

    def refresh(self):self.task('Reading calculator directory…',lambda c:c.directory(),self.load_rows)
    def load_rows(self,rows):self.rows=rows;self.render_rows()
    def render_rows(self):
        self.tree.delete(*self.tree.get_children());term=self.filter.get().casefold();n=0
        for i,row in enumerate(self.rows):
            name=visible_name(row);typ=TYPES.get(row['type'],f'Type {row["type"]}')
            if term not in (name+' '+typ).casefold():continue
            self.tree.insert('','end',iid=str(i),values=(name,typ,row['size'],'1' if row['mem'] else '0'));n+=1
        self.count.configure(text=f'{n} / {len(self.rows)} variables')
    def selected(self):
        sel=self.tree.selection()
        if not sel:messagebox.showinfo('Evo Connect','Select a calculator variable first.');return None
        return self.rows[int(sel[0])]
    def info(self):
        def done(text):self.log(text);self.tabs.select(self.console_tab)
        self.task('Reading device attributes…',lambda c:c.run('info'),done)
    def download(self):
        if self.busy:return
        row=self.selected()
        if not row:return
        folder=filedialog.askdirectory(title='Choose download folder')
        if not folder:return
        # Isolate every transfer, including malformed response diagnostics.
        dst=Path(tempfile.mkdtemp(prefix='evo-download-',dir=folder))/(file_stem(row)+'.cbor')
        self.task(f'Downloading to {dst.parent}',lambda c:c.pull(row,dst),lambda p:self.status.set(f'Saved {p}'))
    def open_selected(self):
        if self.busy:return
        row=self.selected()
        if not row:return
        if row['type']==15 and not self.confirm_editor():return
        dst=Path(tempfile.mkdtemp(prefix='pull-',dir=self.workspace))/(file_stem(row)+'.cbor')
        self.task('Downloading '+visible_name(row)+'…',lambda c:c.pull(row,dst),self.show_cbor)
    def show_cbor(self,path):
        obj=codec.cbor_load(Path(path).read_bytes());typ=obj['metaData']['type']
        if typ==15:
            rec,src,suffix=codec.python_record(obj)
            name=rec[12:12+int.from_bytes(rec[8:12],'little')].decode('ascii')
            self.set_source(src.decode('utf-8'),name+'.py');self.tabs.select(self.edit_tab)
            if suffix:self.log(f'Opaque suffix retained in original envelope: {len(suffix)} bytes ({suffix[:32].hex()})')
        elif typ==5:
            dst=Path(tempfile.mkdtemp(prefix='image-',dir=self.workspace))/'image.png';codec.image_variable_png(path,dst);self.show_image(dst)
        else:
            self.log(f'{path.name}: type {typ}, {len(obj["data"])} bytes; raw CBOR only');self.tabs.select(self.console_tab)
    def screen(self):
        dst=Path(tempfile.mkdtemp(prefix='screen-',dir=self.workspace))/'screen.png'
        self.task('Capturing calculator screen…',lambda c:(c.run('screen','-o',dst),dst)[1],self.show_image)
    def show_image(self,path):
        self.preview_file=Path(path);self.image_label.configure(text=self.preview_file.name);self.tabs.select(self.view_tab);self.redraw_image()
    def redraw_image(self):
        if not self.preview_file:return
        from PIL import Image,ImageTk
        with Image.open(self.preview_file) as im:
            w,h=max(self.image_canvas.winfo_width(),1),max(self.image_canvas.winfo_height(),1)
            scale=min(w/im.width,h/im.height);size=(max(1,int(im.width*scale)),max(1,int(im.height*scale)))
            self.photo=ImageTk.PhotoImage(im.resize(size,Image.Resampling.NEAREST))
        self.image_canvas.delete('all');self.image_canvas.create_image(w//2,h//2,image=self.photo)
    def save_image(self):
        if not self.preview_file:return
        dst=filedialog.asksaveasfilename(defaultextension='.png',filetypes=[('PNG','*.png')],initialfile=self.preview_file.name)
        if dst:self.safe_write(lambda:copy_new(self.preview_file,dst))
    def safe_write(self,fn):
        try:fn();self.status.set('Saved local file.')
        except Exception as exc:messagebox.showerror('Save failed',str(exc))
    def open_local(self):
        path=filedialog.askopenfilename(filetypes=[('Evo files','*.py *.cbor *.png'),('All files','*')])
        if not path:return
        try:
            p=Path(path)
            if p.suffix.lower()=='.py':
                if self.confirm_editor():self.set_source(p.read_bytes().decode('utf-8'),p.name);self.tabs.select(self.edit_tab)
            elif p.suffix.lower()=='.cbor':
                if codec.cbor_load(p.read_bytes())['metaData']['type']!=15 or self.confirm_editor():self.show_cbor(p)
            elif p.suffix.lower()=='.png':self.show_image(p)
            else:raise ValueError('Choose a .py, .cbor, or .png file.')
        except Exception as exc:messagebox.showerror('Open failed',str(exc))
    def set_source(self,source,name):
        self.editor.delete('1.0','end');self.editor.insert('1.0',source);self.editor.edit_reset();self.editor.edit_modified(False);self.editor_name.set(name);self.dirty=False;self.highlight()
    def modified(self,_):
        if self.editor.edit_modified():self.dirty=True;self.editor.edit_modified(False);self.highlight()
    def highlight(self):
        import io,keyword,tokenize
        for tag in ('keyword','string','comment'):self.editor.tag_remove(tag,'1.0','end')
        try:
            for tok in tokenize.generate_tokens(io.StringIO(self.editor.get('1.0','end-1c')).readline):
                tag='string' if tok.type==tokenize.STRING else 'comment' if tok.type==tokenize.COMMENT else 'keyword' if tok.type==tokenize.NAME and keyword.iskeyword(tok.string) else None
                if tag:self.editor.tag_add(tag,f'{tok.start[0]}.{tok.start[1]}',f'{tok.end[0]}.{tok.end[1]}')
        except (tokenize.TokenError,IndentationError,SyntaxError):pass
    def confirm_editor(self):return not self.dirty or messagebox.askyesno('Unsaved edits','Discard unsaved editor changes?')
    def new_source(self):
        if self.confirm_editor():self.set_source('','Untitled.py');self.tabs.select(self.edit_tab)
    def source(self):return self.editor.get('1.0','end-1c').encode('utf-8')
    def save_source(self):
        dst=filedialog.asksaveasfilename(defaultextension='.py',filetypes=[('Python','*.py')],initialfile=self.editor_name.get())
        if not dst:return
        def save():
            with open(dst,'xb') as f:f.write(self.source())
            self.editor_name.set(Path(dst).name);self.dirty=False
        self.safe_write(save)
    def upload(self):
        if self.busy:return
        name=simpledialog.askstring('Upload as new','New calculator name (1–8 uppercase letters):',initialvalue=Path(self.editor_name.get()).stem.upper()[:8])
        if not name:return
        name=name.strip().upper();src=self.source()
        try:codec.pack_python(name,src)
        except Exception as exc:messagebox.showerror('Invalid program',str(exc));return
        folder=filedialog.askdirectory(title='Choose folder for upload readback evidence')
        if not folder:return
        if not messagebox.askyesno('Confirm upload',f'Create {name} on the calculator? Existing variables cannot be overwritten. Upload will be read back and verified.'):return
        evidence=Path(tempfile.mkdtemp(prefix='evo-upload-',dir=folder));p=evidence/(name+'.py');p.write_bytes(src)
        def run(c):
            c.run('push',p,'--name',name,'--experimental','--readback',evidence/(name+'.readback.cbor'))
            return c.directory()
        self.task(f'Uploading {name}; evidence: {evidence}',run,lambda rows:(self.load_rows(rows),self.status.set(f'Uploaded and verified {name}; evidence: {evidence}')))
    def backup(self):
        folder=filedialog.askdirectory(title='Choose parent backup folder')
        if not folder:return
        dst=Path(tempfile.mkdtemp(prefix='evo-backup-',dir=folder))
        def done(m):
            ok=sum(x['status']=='ok' for x in m['variables']);n=len(m['variables']);self.status.set(f'Backup: {ok}/{n} validated. {dst}');messagebox.showinfo('Backup result',f'{ok}/{n} variables validated. Failures and diagnostics listed in manifest.json.\n{dst}')
        self.task(f'Backing up calculator into {dst}…',lambda c:c.backup(dst),done)
    def save_log(self):
        dst=filedialog.asksaveasfilename(defaultextension='.txt',initialfile='evo-log.txt')
        if dst:
            def save():
                with open(dst,'x',encoding='utf-8') as f:f.write(self.log_widget.get('1.0','end-1c'))
            self.safe_write(save)
    def close(self):
        if self.busy:messagebox.showinfo('Transfer in progress','Wait for this transfer to finish before closing.');return
        if not self.confirm_editor():return
        self.tmp.cleanup();self.root.destroy()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--open',type=Path,help='preview a local CBOR or PNG file at launch');a=p.parse_args()
    root=tk.Tk();app=App(root)
    if a.open:
        if a.open.suffix.lower()=='.cbor':app.show_cbor(a.open)
        else:app.show_image(a.open)
    root.mainloop()

if __name__=='__main__':main()
