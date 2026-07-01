"""Extract just date,direction,entry from signals_only.csv and emit a tiny gzip+base64
blob (integrity-checked, safe to paste). SL/TPs are derived, so these 3 fields suffice.
Run ON THE VPS in the folder with signals_only.csv."""
import re
import gzip
import base64

rows = []
for line in open("signals_only.csv", encoding="utf-8"):
    if "\t" not in line:
        continue
    date, text = line.rstrip("\n").split("\t", 1)
    d = re.search(r"Direction:\s*(BUY|SELL)", text)
    e = re.search(r"Entry Zone\s*:?\s*(\d+)", text)
    if d and e:
        rows.append(f"{date},{d.group(1)},{e.group(1)}")

blob = base64.b64encode(gzip.compress("\n".join(rows).encode())).decode()
print("rows:", len(rows))
print("---BLOB (copy the whole next line)---")
print(blob)
