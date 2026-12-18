"""Downloads the files of the GoiEner smart meters data set from Zenodo (record 7362094) via the public API.

Usage:   python fetch_goiener_zenodo.py
Output:  EU_data/zenodo/<file name>  (raw.tzst, imp-pre.tzst, imp-in.tzst, imp-post.tzst, metadata.csv; approx. 3.9 GB)

Each file is first downloaded as <name>.part and renamed to its final name only after the MD5 checksum matches.
Files that already exist under their final name are skipped (if interrupted, just run the script again).
Source: https://zenodo.org/records/7362094 (DOI 10.5281/zenodo.7362094), GoiEner / Universidad de Deusto.
"""
import hashlib
import json
import os
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "EU_data", "zenodo")
RECORD_URL = "https://zenodo.org/api/records/7362094"
CHUNK = 1024 * 1024                                      # 1 MB per read -> the file never sits in memory as a whole


def download(url, path, expected_md5):
    """Streams a file to <path>.part, checks its MD5 and only then renames it to <path>."""
    tmp = path + ".part"
    md5 = hashlib.md5()
    done = 0
    with urllib.request.urlopen(url, timeout=300) as response, open(tmp, "wb") as f:
        while chunk := response.read(CHUNK):
            f.write(chunk)
            md5.update(chunk)
            done += len(chunk)
            if done % (100 * CHUNK) < CHUNK:             # progress message roughly every 100 MB
                print(f"  {done / 1e9:.2f} GB")
    if md5.hexdigest() != expected_md5:
        raise ValueError(f"zła suma MD5 dla {path} – uruchom skrypt ponownie")
    os.replace(tmp, path)


def main():
    os.makedirs(OUT, exist_ok=True)
    with urllib.request.urlopen(RECORD_URL, timeout=60) as response:
        record = json.load(response)                         # record metadata, including the "files" list

    files = record["files"]
    for i, f in enumerate(files, 1):
        path = os.path.join(OUT, f["key"])
        if os.path.exists(path):                             # final name exists only after a successful MD5 check
            print(f"[{i}/{len(files)}] {f['key']} już jest, pomijam")
            continue
        algo, expected = f["checksum"].split(":")            # e.g. "md5:6af6b9f6..."
        assert algo == "md5", f"nieobsługiwany typ sumy kontrolnej: {algo}"
        print(f"[{i}/{len(files)}] pobieram {f['key']} ({f['size'] / 1e9:.2f} GB)")
        download(f["links"]["self"], path, expected)
        print("  OK, suma MD5 zgodna")


if __name__ == "__main__":
    main()
