"""Verify the actual Windows workflow archive before uploading it."""
import sys
import zipfile


def verify(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("Windows ZIP CRC failure")
        names = {i.filename.replace("\\", "/").lower(): i for i in archive.infolist()}
        for name in ("PrismGate.exe", "runtime/python/python.exe",
                     "gateways/AIStudio2API/aistudio2api.exe", "gateways/Gemini2API/gemini-web2api.exe",
                     "gateways/FlowMusic2API/flowmusic2api.exe", "gateways/Grok2API/grok2api.exe"):
            with archive.open(names[name.lower()]) as stream:
                if stream.read(2) != b"MZ":
                    raise ValueError(f"Invalid executable: {name}")
        for name in names:
            if name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", "/.env", ".key")):
                raise ValueError("Unexpected runtime data in Windows archive")
    print("PASS Windows ZIP integrity, executables and runtime data checks")


if __name__ == "__main__":
    verify(sys.argv[1])
