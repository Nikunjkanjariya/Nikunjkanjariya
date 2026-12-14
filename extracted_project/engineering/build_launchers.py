"""Recreate the Windows launchers with pip's upstream distlib executable stubs."""
import io
from pathlib import Path
import zipfile
from pip._vendor import distlib

ROOT=Path(__file__).resolve().parents[1]
for name,stub,interpreter,entry in [
    ("Kangsiyali_HMI.exe","w64.exe","pythonw.exe","from desktop import open_hmi\nopen_hmi()"),
    ("Kangsiyali_Server.exe","t64.exe","python.exe","from desktop import open_server\nopen_server()"),
    ("Kangsiyali_Pair_FAT.exe","w64.exe","pythonw.exe","from fat_demo import main\nmain()"),
    ("Station_Administration.exe","t64.exe","python.exe","from admin import main\nmain()"),
    ("Install_Kangsiyali.exe","w64.exe","pythonw.exe","from install import install\ninstall()"),
]:
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr("__main__.py","from pathlib import Path\nimport sys\nsys.path.insert(0,str(Path(sys.argv[0]).resolve().parent/'app'))\n"+entry+"\n")
    loader=(Path(distlib.__file__).parent/stub).read_bytes()
    (ROOT/name).write_bytes(loader+f"#!<launcher_dir>\\runtime\\{interpreter}\r\n".encode()+payload.getvalue())
