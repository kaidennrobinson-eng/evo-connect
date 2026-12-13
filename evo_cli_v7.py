#!/usr/bin/env python3
"""TI-84 Evo HH01 client v7: bounded Python record parsing and source verification."""
import argparse, collections, hashlib, json, struct, sys
from pathlib import Path
from urllib.parse import quote

VID, PID = 0x0451, 0xE018
HELLO = bytes.fromhex('7e3020402d2359317e2e22354d')
REPLY_HELLO = bytes.fromhex('7e2520402d2359317e2e22354d')

def checksum(data):
    s = sum(data)
    return 32 + ((s + ((s & 192) >> 6)) & 63)

def build_frame(seq, tag, payload=b'', *, long=False):
    """seq is the wire byte (0x20..0x5f); payload is already wire-encoded."""
    if not 32 <= seq <= 95: raise ValueError('wire sequence outside 0x20..0x5f')
    if isinstance(tag, str): tag = ord(tag)
    n = len(payload)
    if n <= 91 and not long:
        body = bytes((n+35, seq, tag)) + payload
    else:
        hi, lo = divmod(n+1, 95)
        if hi > 94: raise ValueError('long packet too large')
        h = bytes((32,seq,tag,hi+32,lo+32))
        body = h + bytes((checksum(h),)) + payload
    return b'\x01' + body + bytes((checksum(body),13))

def parse_frame(f):
    if len(f)<6 or f[0]!=1 or f[-1]!=13: raise ValueError('invalid frame boundary')
    if checksum(f[1:-2])!=f[-2]: raise ValueError('packet checksum mismatch')
    if f[1]==32:
        if len(f)<9 or checksum(f[1:6])!=f[6]: raise ValueError('long header checksum mismatch')
        if (f[4]-32)*95+f[5]-32 != len(f)-8: raise ValueError('long length mismatch')
        data=f[7:-2]
    else:
        if f[1]-32 != len(f)-3: raise ValueError('short length mismatch')
        data=f[4:-2]
    return f[2],chr(f[3]),data

class Framer:
    def __init__(self): self.buf=bytearray()
    def feed(self,data):
        self.buf.extend(data); out=[]
        while self.buf:
            i=self.buf.find(b'\x01')
            if i<0: self.buf.clear(); break
            if i: del self.buf[:i]
            if len(self.buf)<2: break
            if self.buf[1]==32:
                if len(self.buf)<7: break
                n=(self.buf[4]-32)*95+self.buf[5]-32+8
            else: n=self.buf[1]-32+3
            if n<6 or n>9033: raise ValueError('invalid packet length')
            if len(self.buf)<n: break
            f=bytes(self.buf[:n]); del self.buf[:n]
            parse_frame(f); out.append(f)
        return out

def decode_wire(data):
    it=iter(data); out=bytearray()
    def atom(b):
        if b==35:
            v=next(it)
            return v if v in (35,126) else v^64
        return b
    try:
        for b in it:
            if b==126:
                n=next(it)-32
                if not 1<=n<=94: raise ValueError('invalid repeat count')
                out.extend(bytes((atom(next(it)),))*n)
            else: out.append(atom(b))
    except StopIteration: raise ValueError('truncated wire escape') from None
    return bytes(out)

def encode_wire(data):
    out=bytearray()
    for b in data:
        if b in (35,126): out.extend((35,b))
        elif b<32 or 128<=b<160 or b in (127,255): out.extend((35,b^64))
        else: out.append(b)
    return bytes(out)

def cbor_load(data):
    """Small decoder for the CBOR subset in captured HH01 messages."""
    p=0; stop=object()
    def take(n):
        nonlocal p
        if p+n>len(data):
            raise ValueError(f'truncated CBOR at decoded offset {p} (0x{p:x}): requested {n} bytes, {len(data)-p} available, total {len(data)}')
        v=data[p:p+n];p+=n;return v
    def read():
        b=take(1)[0]; major,ai=b>>5,b&31
        if b==255: return stop
        if ai<24: n=ai
        elif ai in (24,25,26,27): n=int.from_bytes(take(1<<(ai-24)),'big')
        elif ai==31: n=None
        else: raise ValueError('unsupported CBOR additional info')
        if major==0:return n
        if major==1:return -1-n
        if major in (2,3):
            if n is None: raise ValueError('indefinite string unsupported')
            v=take(n);return v if major==2 else v.decode('utf8')
        if major in (4,5):
            obj=[] if major==4 else {}; count=0
            while n is None or count<n:
                k=read()
                if k is stop:
                    if n is not None: raise ValueError('unexpected CBOR break')
                    break
                if major==4: obj.append(k)
                else: obj[k]=read()
                count+=1
            return obj
        if major==7 and ai in (20,21,22): return {20:False,21:True,22:None}[ai]
        raise ValueError(f'unsupported CBOR type {major}/{ai}')
    val=read()
    if p!=len(data): raise ValueError(f'{len(data)-p} trailing CBOR bytes')
    return val

def screen_png(body,path):
    from PIL import Image
    obj=cbor_load(body); w,h,bpp=obj['width'],obj['height'],obj['bpp']; pix=obj['data']
    if (w,h,bpp)!=(320,240,16) or len(pix)!=w*h*2: raise ValueError('incomplete/unexpected framebuffer')
    img=Image.new('RGB',(w,h)); img.putdata([((v>>11)*255//31,((v>>5)&63)*255//63,(v&31)*255//31) for (v,) in struct.iter_unpack('<H',pix)])
    img.save(path)

def image_variable_png(path, output):
    from PIL import Image
    obj = cbor_load(Path(path).read_bytes())
    if not isinstance(obj, dict) or obj.get('metaData', {}).get('type') != 5:
        raise ValueError('not a type-5 image variable')
    r = obj.get('data')
    if not isinstance(r, bytes) or obj.get('size') != len(r):
        raise ValueError('inconsistent image record size')
    if len(r) != 33601 or r[0] != 0x16:
        raise ValueError('unrecognized image layout (expected Image1 format: 33601 bytes, marker 0x16)')
    pixels = [((v >> 11)*255//31, ((v >> 5)&63)*255//63, (v&31)*255//31)
              for (v,) in struct.iter_unpack('<H', r[1:])]
    im = Image.new('RGB', (160,105))
    im.putdata(pixels)
    im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    with Path(output).open('xb') as f:
        im.save(f, format='PNG')
    print(f'Saved image {output} (160 x 105, RGB565)')


def pcap_frames(path):
    a=Path(path).read_bytes(); p=0; fs={1:Framer(),130:Framer()}
    while p<len(a):
        t,l=struct.unpack_from('<II',a,p)
        if l<12 or p+l>len(a): raise ValueError('invalid pcapng block')
        if t==6:
            n=struct.unpack_from('<I',a,p+20)[0]; d=a[p+28:p+28+n]
            if len(d)>64 and d[9]==3 and ((d[10]==1 and d[8]==83) or (d[10]==130 and d[8]==67)):
                for f in fs[d[10]].feed(d[64:]): yield d[10],f
        p+=l

def captured_responses(path):
    url=None; chunks=[]; collecting=False
    for ep,f in pcap_frames(path):
        seq,tag,d=parse_frame(f)
        if ep==1 and tag=='F': url=d; collecting=False; chunks=[]
        if ep==130 and tag=='F' and d==b'youaskedforthis': collecting=True; chunks=[]
        if ep==130 and collecting:
            if tag=='D': chunks.append(d)
            elif tag=='B':
                yield url,decode_wire(b''.join(chunks)); collecting=False

class USB:
    def __init__(self,debug=False): self.debug=debug;self.pending=collections.deque();self.framer=Framer();self.detached=[];self.claimed=[]
    def __enter__(self):
        import usb.core,usb.util
        self.core,self.util=usb.core,usb.util
        self.dev=usb.core.find(idVendor=VID,idProduct=PID)
        if self.dev is None: raise RuntimeError('TI-84 Evo not found')
        try:
            for n in (0,1):
                if self.dev.is_kernel_driver_active(n):self.dev.detach_kernel_driver(n);self.detached.append(n)
                usb.util.claim_interface(self.dev,n);self.claimed.append(n)
            self.dev.ctrl_transfer(0x21,0x20,0,0,b'\x00\xc2\x01\x00\x00\x00\x08')
            self.dev.ctrl_transfer(0x21,0x22,3,0,None)
            for _ in range(32):
                try:self.dev.read(0x82,4096,timeout=60)
                except usb.core.USBTimeoutError:break
            return self
        except Exception:
            self.__exit__(None,None,None);raise
    def __exit__(self,*args):
        for n in reversed(self.claimed):
            try:self.util.release_interface(self.dev,n)
            except self.core.USBError:pass
        for n in self.detached:
            try:self.dev.attach_kernel_driver(n)
            except self.core.USBError:pass
        self.util.dispose_resources(self.dev)
    def send(self,seq,tag,d=b'',long=False):
        f=build_frame(seq,tag,d,long=long)
        if self.debug:print('OUT',hex(seq),tag,len(d),file=sys.stderr)
        self.dev.write(1,f,timeout=3000)
    def recv(self):
        while not self.pending:
            self.pending.extend(self.framer.feed(bytes(self.dev.read(0x82,4096,timeout=5000))))
        r=parse_frame(self.pending.popleft())
        if self.debug:print(' IN',hex(r[0]),r[1],len(r[2]),file=sys.stderr)
        return r

def expect_ack(link,seq):
    s,t,d=link.recv()
    if (s,t)!=(seq,'Y'):raise RuntimeError(f'expected ACK {seq:#x}, got {s:#x} {t} {d[:80]!r}')
    return d

def start(link,url):
    link.send(32,'S',HELLO);expect_ack(link,32)
    wire=encode_wire(url.encode('ascii'));link.send(33,'F',wire)
    if expect_ack(link,33)!=wire:raise RuntimeError('URL echo mismatch')

def get(link,url,*,wire_callback=None):
    start(link,url)
    for s,t,d in ((34,'A',b'""B81!1@ '),(35,'D',b'h'),(36,'Z',b''),(37,'B',b'')):
        link.send(s,t,d);expect_ack(link,s)
    chunks=[]; expected=32; last=None; declared=None
    while True:
        s,t,d=link.recv()
        if t in ('E','N'):raise RuntimeError(f'device returned {t}: {d!r}')
        if last is not None and s==last[0]:
            if (s,t,d)!=last[:3]:raise RuntimeError('inconsistent retransmission')
            link.send(s,'Y',last[3]);continue
        if s!=expected:raise RuntimeError(f'expected seq {expected:#x}, got {s:#x}')
        if t=='S':ack=REPLY_HELLO
        elif t=='F':
            if d!=b'youaskedforthis':raise RuntimeError('unexpected response name')
            ack=d
        elif t=='A':
            # Captured Kermit length attribute: # followed by digit-count + 0x20.
            if d.startswith(b'""B8') and len(d)>=7 and d[4]==49:
                k=d[5]-32
                if d[6:6+k].isdigit():declared=int(d[6:6+k])
            ack=b'Y'
        elif t=='D':chunks.append(d);ack=b''
        elif t in ('Z','B'):ack=b''
        else:raise RuntimeError(f'unexpected response tag {t}')
        link.send(s,'Y',ack);last=(s,t,d,ack);expected=32+((s-32+1)%64)
        if t=='B':break
    wire=b''.join(chunks)
    if wire_callback is not None:wire_callback(wire,declared)
    body=decode_wire(wire)
    if getattr(link,'debug',False):
        print(f'Response: {len(chunks)} D packets, {len(wire)} wire bytes, {len(body)} decoded bytes, declared length {declared}',file=sys.stderr)
    if declared not in (None,0,len(body)):raise ValueError(f'declared {declared}, received {len(body)} decoded bytes')
    return body

def push(link,url,body):
    # Only complete HH01 CBOR variable envelopes; no firmware endpoints.
    obj=cbor_load(body)
    if not isinstance(obj,dict) or not isinstance(obj.get('metaData'),dict) or 'data' not in obj:raise ValueError('expected pulled variable CBOR envelope')
    # Observed push adds 1b00 after the complete CBOR map; meaning unknown.
    body += b'\x1b\x00'
    start(link,url)
    size=str(len(body)).encode();attr=b'""B81'+bytes((32+len(size),))+size+b'@ '
    link.send(34,'A',attr);expect_ack(link,34)
    seq=35; wire=encode_wire(body)
    # Do not split escape pairs; uncompressed tokens are at most 2 bytes.
    while wire:
        cut=min(2000,len(wire));i=0
        while i<cut:
            step=2 if wire[i]==35 else 1
            if i+step>cut:break
            i+=step
        link.send(seq,'D',wire[:i],long=True);expect_ack(link,seq);wire=wire[i:];seq=32+((seq-31)%64)
    link.send(seq,'Z');expect_ack(link,seq);seq=32+((seq-31)%64)
    link.send(seq,'B');expect_ack(link,seq)

class CaptureLink:
    def __init__(self, frames): self.frames=iter(frames)
    def send(self,seq,tag,d=b'',long=False):
        ep,f=next(self.frames)
        if ep!=1 or f!=build_frame(seq,tag,d,long=long):raise ValueError('capture replay outbound mismatch')
    def recv(self):
        ep,f=next(self.frames)
        if ep!=130:raise ValueError('capture replay direction mismatch')
        return parse_frame(f)

def json_default(o):
    if isinstance(o,bytes):return {'hex':o.hex()}
    raise TypeError(type(o).__name__)

def name_url(tokens,dtype,write=False):
    name=quote(''.join(chr(0xe800|b) for b in bytes.fromhex(tokens)),safe='')
    return ('hh01/xfr/var' if write else 'hh01/get/hh01/xfr/var')+f'?name={name}&type={dtype}'

DIRECTORY_URL = 'hh01/get/hh01/inf/res?name=directory&gotohome=1'

def directory_entries(body):
    obj = cbor_load(body)
    if not isinstance(obj, dict) or not isinstance(obj.get('data'), list):
        raise ValueError('unexpected directory envelope')
    return obj['data']

def display_name(entry):
    return entry['dispName'].decode('utf-8', errors='backslashreplace')

def lookup(entries, name, dtype=None):
    matches = [e for e in entries if display_name(e) == name and (dtype is None or e['type'] == dtype)]
    if not matches:
        matches = [e for e in entries if display_name(e).casefold() == name.casefold() and (dtype is None or e['type'] == dtype)]
    if len(matches) != 1:
        raise ValueError(f'{name!r}: ' + ('not in directory' if not matches else 'ambiguous name; specify --type or use raw --tokens'))
    return matches[0]

def directory_name_url(entry):
    # Preserve all UTF-16LE code units, including E4xx digit tokens.
    tok = entry['tokName']
    if not isinstance(tok, bytes) or not tok or len(tok) % 2:
        raise ValueError('invalid directory token bytes')
    name = tok.decode('utf-16-le')
    return 'hh01/get/hh01/xfr/var?name=' + quote(name, safe='') + f'&type={entry["type"]}'

def list_directory(entries):
    print(f'{"NAME":16} {"TYPE":>5} {"BYTES":>9}  TOKEN (UTF-16LE hex)')
    for e in entries:
        name = display_name(e)
        # Keep private-use glyphs readable even if terminal has no TI font.
        name = ''.join(f'\\u{ord(c):04x}' if 0xe000 <= ord(c) <= 0xf8ff else c for c in name)
        print(f'{name:16} {e["type"]:5} {e["size"]:9}  {e["tokName"].hex()}')

def python_record(obj):
    # Observed type-15 record layout; reject unrecognized variants.
    if not isinstance(obj, dict) or obj.get('metaData', {}).get('type') != 15:
        raise ValueError('not a type-15 Python variable')
    r = obj.get('data')
    if not isinstance(r, bytes) or len(r) < 19 or r[:4] != b'\x13\x01\x00\x00':
        raise ValueError('unrecognized Python record header')
    total, n = struct.unpack_from('<II', r, 4)
    end = 12 + n
    if obj.get('size') != len(r) or n == 0 or not end + 5 < total <= len(r):
        raise ValueError('inconsistent Python record size or name length')
    # Extra bytes are outside the internally declared record. Their meaning
    # is unknown (HELLO: AR; HELLONEW log: upp). Never infer source from them.
    suffix = r[total:]
    r = r[:total]
    if r[end] != 0 or r[end+4] != 2 or r[-1] != 0:
        raise ValueError('unrecognized Python record delimiters')
    source = r[end+5:-1]
    if int.from_bytes(r[end+1:end+4], 'little') != len(source):
        raise ValueError('inconsistent Python source length')
    source.decode('utf-8')  # reject unsupported/non-text representations
    return r, source, suffix

def python_source(obj):
    return python_record(obj)[1]

def report_suffix(suffix):
    if suffix:
        print(f'Warning: {len(suffix)} opaque byte(s) outside Python record: {suffix[:32].hex()} (preserved in CBOR)', file=sys.stderr)

def extract_python(path, output):
    _, source, suffix = python_record(cbor_load(Path(path).read_bytes()))
    report_suffix(suffix)
    with Path(output).open('xb') as f:
        f.write(source)
    print(f'Saved Python source {output} ({len(source)} bytes)')

def pull_diagnostic(link,url,output):
    """Preserve exact wire and decoded response on parser/length failure."""
    output=Path(output)
    received={}
    def remember(wire,declared):
        received.update(wire=wire,declared=declared)
    try:
        body=get(link,url,wire_callback=remember)
        obj=cbor_load(body)
        if not isinstance(obj,dict) or not isinstance(obj.get('data'),bytes):
            raise ValueError('unexpected variable envelope structure')
        if obj.get('size') != len(obj['data']):
            raise ValueError('variable envelope size mismatch')
    except Exception:
        if 'wire' in received:
            wire=received['wire']
            wire_path=Path(str(output)+'.wire.bin')
            wire_path.write_bytes(wire)
            print(f'Saved wire payload: {wire_path} ({len(wire)} bytes); declared response length: {received["declared"]}',file=sys.stderr)
            try:
                decoded=decode_wire(wire)
            except ValueError as exc:
                print(f'Wire decoding failed: {exc}',file=sys.stderr)
            else:
                decoded_path=Path(str(output)+'.decoded.bin')
                decoded_path.write_bytes(decoded)
                print(f'Saved unvalidated decoded payload: {decoded_path} ({len(decoded)} bytes)',file=sys.stderr)
                print(f'First 96 bytes: {decoded[:96].hex(" ")}',file=sys.stderr)
                print(f'Last 32 bytes: {decoded[-32:].hex(" ")}',file=sys.stderr)
        raise
    output.write_bytes(body)
    print('Saved CBOR envelope',output)
    print(f'Envelope: {len(body)} bytes; data: {len(obj["data"])} bytes; reported size: {obj.get("size")}')

def cbor_head(major, n):
    if n < 24: return bytes((major*32+n,))
    for code, width in ((24,1),(25,2),(26,4),(27,8)):
        if n < 1 << (8*width): return bytes((major*32+code,))+n.to_bytes(width,'big')
    raise ValueError('CBOR length too large')


def cbor_encode(obj):
    # Indefinite maps and definite byte/text strings, as in captured envelopes.
    if isinstance(obj, bool): return b'\xf5' if obj else b'\xf4'
    if isinstance(obj, int) and obj >= 0: return cbor_head(0,obj)
    if isinstance(obj, bytes): return cbor_head(2,len(obj))+obj
    if isinstance(obj, str):
        data=obj.encode('utf8'); return cbor_head(3,len(data))+data
    if isinstance(obj, dict):
        return b'\xbf'+b''.join(cbor_encode(k)+cbor_encode(v) for k,v in obj.items())+b'\xff'
    raise ValueError('unsupported CBOR packing type')


def pack_python(name, source):
    # Limit first implementation to the observed uppercase E8xx letter tokens.
    if not 1 <= len(name) <= 8 or any(c not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' for c in name):
        raise ValueError('use a calculator name of 1–8 uppercase ASCII letters')
    if not source or b'\x00' in source or not source.isascii():
        raise ValueError('experimental importer accepts nonempty ASCII source without NULs')
    # Keep byte contents unchanged; do not execute the source.
    compile(source, name+'.py', 'exec')
    if len(source) >= 1 << 24: raise ValueError('source exceeds record length field')
    tokens=bytes(ord(c)-65 for c in name)
    namebytes=name.encode('ascii')
    total=18+len(namebytes)+len(source)
    record=struct.pack('<III',0x113,total,len(namebytes))+namebytes+b'\x00'+len(source).to_bytes(3,'little')+b'\x02'+source+b'\x00'
    obj={'metaData':{'type':15,'version':1,'flags':1,'name':b''.join(bytes((b,0xe8)) for b in tokens)+b'\x00\x00'},'version':1,'size':len(record),'data':record}
    body=cbor_encode(obj)
    if python_source(cbor_load(body)) != source: raise ValueError('internal packing round-trip failed')
    return tokens.hex(),body


def verify_python_readback(got, expected):
    got_record, got_source, suffix = python_record(got)
    expected_record, expected_source, _ = python_record(expected)
    report_suffix(suffix)
    if (got.get('metaData', {}).get('name') != expected['metaData']['name']
            or got_record != expected_record or got_source != expected_source):
        raise ValueError('readback mismatch: internal record or source differs; inspect before retrying')
    return got_source


def upload_python(link, name, tokens, body, memtarget, readback=None):
    # Refuse any existing display name, even of a different type.
    expected=cbor_load(body)
    if readback is not None and Path(readback).exists():
        raise FileExistsError(f'readback path already exists: {readback}')
    entries=directory_entries(get(link,DIRECTORY_URL))
    if any(display_name(e).casefold()==name.casefold() or e.get('tokName')==expected['metaData']['name'][:-2] for e in entries):
        raise ValueError('variable already exists; Python importer refuses to overwrite')
    push(link,name_url(tokens,15,True)+f'&memtarget={memtarget}&policy=0',body)
    print('Upload acknowledged; reading back to verify...',file=sys.stderr)
    raw=get(link,name_url(tokens,15))
    if readback is not None:
        with Path(readback).open('xb') as f:f.write(raw)
        print(f'Saved unmodified readback: {readback}')
    source=verify_python_readback(cbor_load(raw), expected)
    print(f'Uploaded and verified {name} ({len(source)} source bytes)')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--debug',action='store_true');sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('dir');sub.add_parser('info');sub.add_parser('ls')
    x=sub.add_parser('extract');x.add_argument('file',type=Path);x.add_argument('-o',required=True)
    vs=sub.add_parser('verify-source');vs.add_argument('envelope',type=Path);vs.add_argument('source',type=Path);vs.add_argument('--name')
    im=sub.add_parser('image');im.add_argument('file',type=Path);im.add_argument('-o',required=True)
    s=sub.add_parser('screen');s.add_argument('-o',default='evo_screen_fixed.png');s.add_argument('--capture',type=Path)
    q=sub.add_parser('pull');q.add_argument('name',nargs='?');q.add_argument('--tokens',help='legacy E8xx low token bytes in hex');q.add_argument('--type',type=int);q.add_argument('-o')
    u=sub.add_parser('push');u.add_argument('file',type=Path);u.add_argument('--tokens');u.add_argument('--type',type=int);u.add_argument('--name',help='new Python variable name');u.add_argument('--memtarget',type=int,choices=(0,1),default=0);u.add_argument('--overwrite',action='store_true');u.add_argument('--experimental',action='store_true');u.add_argument('--readback',type=Path,help='save unmodified Python upload readback to a new local file')
    pk=sub.add_parser('pack');pk.add_argument('file',type=Path);pk.add_argument('--name');pk.add_argument('-o',required=True)
    v=sub.add_parser('verify');v.add_argument('captures',nargs='+',type=Path)
    a=p.parse_args()
    if a.cmd=='verify-source':
        name=a.name or a.source.stem.upper()
        _,body=pack_python(name,a.source.read_bytes())
        source=verify_python_readback(cbor_load(a.envelope.read_bytes()),cbor_load(body))
        print(f'Verified {name}: {len(source)} source bytes; SHA-256 {hashlib.sha256(source).hexdigest()}')
        return
    if a.cmd=='pack':
        name=a.name or a.file.stem.upper()
        tokens,body=pack_python(name,a.file.read_bytes())
        with Path(a.o).open('xb') as f:f.write(body)
        print(f'Packed {name}: {len(body)} CBOR bytes; tokens {tokens}, type 15')
        return
    if a.cmd=='image':
        image_variable_png(a.file,a.o);return
    if a.cmd=='extract':
        extract_python(a.file,a.o);return
    if a.cmd=='pull':
        if (a.name is None)==(a.tokens is None):p.error('give either a variable name or --tokens')
        if a.tokens is not None and (a.type is None or a.o is None):p.error('--tokens requires --type and -o')
        if a.o is None:
            if not a.name.isascii() or not a.name.replace('_','').isalnum():p.error('specify -o for non-alphanumeric names')
            a.o=a.name+'.cbor'
    if a.cmd=='verify':
        for path in a.captures:
            fs=list(pcap_frames(path)); print(path.name,len(fs),'valid frames',sum(f[1]==32 for _,f in fs),'long')
            assert all(build_frame(s,t,d,long=f[1]==32)==f for _,f in fs for s,t,d in (parse_frame(f),))
            for url,body in captured_responses(path):print(' ',url.decode('ascii'),len(body),'decoded bytes');cbor_load(body)
            if path.name in ('01_connect_reload.pcapng','03_send_to_computer.pcapng','screenshot_02.pcapng'):
                link=CaptureLink(fs)
                for url,body in captured_responses(path):
                    if get(link,url.decode('ascii'))!=body:raise ValueError('capture replay body mismatch')
                print('  GET transaction replay passed')
        return
    if a.cmd=='screen' and a.capture:
        for url,body in captured_responses(a.capture):
            if url==b'hh01/get/hh01/sys/screen':screen_png(body,a.o);print('Saved',a.o);return
        raise ValueError('no complete screen response in capture')
    if a.cmd=='push':
        if not a.experimental:raise ValueError('push is untested live; requires --experimental')
        if a.file.suffix.lower()=='.py':
            if a.tokens is not None or a.type is not None or a.overwrite:p.error('Python import uses --name only and never overwrites')
            name=a.name or a.file.stem.upper()
            tokens,body=pack_python(name,a.file.read_bytes())
            with USB(a.debug) as link:upload_python(link,name,tokens,body,a.memtarget,a.readback)
            return
        if a.tokens is None or a.type is None or a.name is not None or a.readback is not None:p.error('CBOR upload requires --tokens and --type; --readback is Python-only')
    with USB(a.debug) as link:
        if a.cmd=='dir':body=get(link,'hh01/get/hh01/inf/res?name=directory&gotohome=1');print(json.dumps(cbor_load(body),default=json_default,indent=2,ensure_ascii=False))
        elif a.cmd=='info':body=get(link,'hh01/get/hh01/sys/attributes');print(json.dumps(cbor_load(body),default=json_default,indent=2,ensure_ascii=False))
        elif a.cmd=='screen':screen_png(get(link,'hh01/get/hh01/sys/screen'),a.o);print('Saved',a.o)
        elif a.cmd=='ls':list_directory(directory_entries(get(link,DIRECTORY_URL)))
        elif a.cmd=='pull':
            if a.name is not None:
                entry=lookup(directory_entries(get(link,DIRECTORY_URL)),a.name,a.type)
                url=directory_name_url(entry)
            else:url=name_url(a.tokens,a.type)
            pull_diagnostic(link,url,a.o)
        elif a.cmd=='push':
            body=a.file.read_bytes();obj=cbor_load(body);md=obj['metaData'];tokens=bytes.fromhex(a.tokens)
            if md.get('type')!=a.type or not isinstance(md.get('name'),bytes) or md['name'][:2*len(tokens)]!=b''.join(bytes((b,0xe8)) for b in tokens) or any(md['name'][2*len(tokens):]):raise ValueError('envelope name/type does not match target')
            push(link,name_url(a.tokens,a.type,True)+f'&memtarget={a.memtarget}&policy={int(a.overwrite)}',body);print('Transfer acknowledged; verify by pulling the variable again.')

if __name__=='__main__':
    try:main()
    except Exception as e: print('Error:',e,file=sys.stderr);sys.exit(1)
