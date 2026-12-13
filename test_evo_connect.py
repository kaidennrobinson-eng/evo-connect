"""Offline synthetic regression checks. No calculator access."""
import json
import sys
import tempfile
from pathlib import Path
import evo_connect as e


def main():
    name='HELLO'; src=b'print("Hello from Linux!")\n'
    tokens,body=e.codec.pack_python(name,src)
    obj=e.codec.cbor_load(body)
    row={'tokName':obj['metaData']['name'][:-2],'dispName':name.encode(),'type':15,'size':obj['size'],'mem':False}
    bad={'tokName':b'\x00\xe8','dispName':b'A','type':15,'size':1,'mem':False}
    entries=e.decode_entries(json.dumps({'data':[row,bad]},default=e.codec.json_default))
    assert entries==[row,bad]
    assert e.visible_name(row)==name and '/' not in e.file_stem({**row,'dispName':b'../a'})
    class Fake(e.Client):
        def run(self,*args):
            if args[0]=='dir':return json.dumps({'data':entries},default=e.codec.json_default)
            if args[0]=='pull':
                dst=Path(args[-1])
                if args[1]=='A':
                    Path(str(dst)+'.decoded.bin').write_bytes(b'broken')
                    raise e.CLIError('truncated CBOR')
                dst.write_bytes(body)
                return ''
            raise AssertionError(args)
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp); c=Fake(); manifest=c.backup(folder)
        assert [v['status'] for v in manifest['variables']]==['ok','failed']
        assert manifest['variables'][1]['files'][0].endswith('.decoded.bin')
        assert json.loads((folder/'manifest.json').read_text())==manifest
        assert len(manifest['variables'][0]['sha256'])==64
        dest=folder/'one.cbor';c.pull(row,dest)
        try:c.pull(row,dest)
        except FileExistsError:pass
        else:raise AssertionError('overwrote file')
        if '--gui' in sys.argv:
            import tkinter as tk
            from PIL import Image
            root=tk.Tk();app=e.App(root);root.update();app.load_rows(entries)
            assert len(app.tree.get_children())==2
            app.filter.set('HELLO');root.update();assert len(app.tree.get_children())==1
            app.show_cbor(dest);root.update();assert app.source()==src and not app.dirty
            p=folder/'synthetic.png';Image.new('RGB',(320,240),'white').save(p);app.show_image(p);root.update();assert app.photo
            app.tmp.cleanup();root.destroy()
    print('Offline tests passed'+(' (including GUI)' if '--gui' in sys.argv else ''))

if __name__=='__main__':main()
