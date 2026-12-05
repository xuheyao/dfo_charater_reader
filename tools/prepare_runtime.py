"""Build the portable Windows Python runtime from the official distribution."""
from pathlib import Path
from urllib.request import urlopen, Request
import zipfile, hashlib, json

ROOT=Path(__file__).resolve().parents[1]
URL='https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
EXPECTED_SHA256='4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
archive=ROOT/'research/python-3.12.10-embed-amd64.zip'
if not archive.exists():
    with urlopen(Request(URL,headers={'User-Agent':'DFO-Reader-Build/0.1'}),timeout=60) as r:
        archive.write_bytes(r.read(40*1024*1024))
runtime=ROOT/'runtime';runtime.mkdir(exist_ok=True)
actual_sha256=hashlib.sha256(archive.read_bytes()).hexdigest()
if actual_sha256 != EXPECTED_SHA256:
    raise ValueError('Python runtime SHA-256 does not match the pinned official 3.12.10 package; extraction refused.')
with zipfile.ZipFile(archive) as z:
    bad=z.testzip()
    if bad is not None:raise ValueError('Python runtime archive is corrupt: '+bad)
    for n in z.namelist():
        target=(runtime/n).resolve()
        if not target.is_relative_to(runtime.resolve()):raise ValueError('Unexpected archive path')
    z.extractall(runtime)
(runtime/'python312._pth').write_text('python312.zip\n.\n..\n../vendor\nimport site\n',encoding='utf-8')
record={'url':URL,'sha256':actual_sha256,'expected_sha256':EXPECTED_SHA256,'sha256_verified':True,'python':'3.12.10','source':'official python.org Windows embeddable package','license':'runtime/LICENSE.txt'}
(ROOT/'research/runtime-source.json').write_text(json.dumps(record,indent=2),encoding='utf-8')
print(json.dumps(record))
