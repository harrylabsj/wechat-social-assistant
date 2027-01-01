"""Exclude WeChat's colored profile badge from the nickname OCR region."""
from __future__ import annotations

import re
import struct
import subprocess
import tempfile
import unicodedata
import zlib
from pathlib import Path

from . import bubble_pixels, ocr

# These are possible OCR artifacts, never unconditional replacements.
SUFFIX = re.compile(r"(?:[.!！。·•,，、:：&＆上♂♀]+[️]?|2)$")


def name_key(text):
    return "".join(unicodedata.normalize("NFKC", text or "").split()).casefold()


def _color(r,g,b):
    if r >= 175 and r-max(g,b)>60 and abs(g-b)<55:
        return "red"
    if b >= 175 and b-r>95 and g-r>45 and b-g>25:
        return "blue"
    return None


def locate(image, box):
    """Match a single head, narrower neck and wider shoulders at the line end."""
    w,h,planes = image
    x,y,width,height = box
    size = round(height*h)
    if size < 8 or size > 180:
        return None
    mid = (1-y-height/2)*h
    end = (x+width)*w
    left = max(0, round(x*w+size*.45), round(end-1.35*size))
    right = min(w, round(end+1.35*size))
    pixels = {}
    for j in range(max(0,int(mid-size*.80)), min(h,int(mid+size*.80)+1)):
        red,green,blue = planes[j]
        for i in range(left,right):
            color = _color(red[i],green[i],blue[i])
            if color:
                pixels.setdefault(color,{}).setdefault(j,[]).append(i)
    hits = []
    for color,rows in pixels.items():
        top,bottom = min(rows),max(rows)
        height_px = bottom-top+1
        a = min(min(row) for row in rows.values())
        b = max(max(row) for row in rows.values())
        span = b-a+1
        if not (.46*size <= height_px <= 1.18*size and .72*height_px <= span <= 1.35*height_px
                and abs((top+bottom)/2-mid) < .3*size and len(rows)>=.82*height_px
                and abs((a+b)/2-end) <= size*.93):
            continue
        def band(start,stop):
            return [row for j,row in rows.items() if start <= (j-top)/height_px < stop]
        head,neck,base = band(.16,.46),band(.52,.78),band(.82,1)
        if not head or not neck or not base:
            continue
        head_width = max(len(row) for row in head)
        if (.26*span <= head_width <= .76*span and min(map(len,neck)) < .85*head_width
                and max(map(len,base)) >= .78*span
                and all(abs(row[0]+row[-1]-a-b)<.4*span for row in head)):
            hits.append((color,a))
    return hits[0] if len(hits)==1 else None


def _read_line(image,box,stop):
    """Re-read only the pixels before the icon, preserving punctuation in the name."""
    w,h,planes = image
    x,y,_,height = box
    pad = max(2,round(height*h*.20))
    left = max(0,round(x*w)-pad)
    top,bottom = max(0,round((1-y-height)*h)-pad), min(h,round((1-y)*h)+pad)
    if stop<=left or bottom<=top:
        return ""
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    rows=bytearray()
    for rgb in planes[top:bottom]:
        rows.append(0)
        for pixel in zip(*(channel[left:stop] for channel in rgb)):
            rows.extend(pixel)
    header=struct.pack(">IIBBBBB",stop-left,bottom-top,8,2,0,0,0)
    with tempfile.TemporaryDirectory(prefix="wsa-name-") as folder:
        path=Path(folder)/"name.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",zlib.compress(rows))+chunk(b"IEND",b""))
        result=ocr.ocr_image_observations(path)
    return " ".join(r.text.strip() for r in sorted(result,key=lambda r:r.bbox_x or 0) if r.text.strip())


def _single_letter(image, box, stop, raw):
    # Vision often returns no text for one Latin letter. A detached dot or
    # exclamation mark would have its own run of ink before the colored badge.
    if not re.fullmatch(r"[A-Za-z][.!！。]",raw):
        return False
    w,h,planes=image
    x,y,_,height=box
    size=round(height*h)
    ink=set()
    for red,green,blue in planes[max(0,round((1-y-height)*h)):round((1-y)*h)]:
        for i in range(max(0,round(x*w)-1),stop):
            if max(red[i],green[i],blue[i])<145:
                ink.add(i)
    return bool(ink and .25*size <= len(ink) <= size and max(ink)-min(ink)+1==len(ink)
                and stop-max(ink) >= .3*size)


def read(path,box,raw):
    try:
        from .friend_card import _image_size
        width,height=_image_size(path)
        if not 0 < width*height <= 20_000_000 or not all(0 <= v <= 1 for v in box):
            return None
        image=bubble_pixels._bmp_planes(path) or bubble_pixels._png_planes(path)
        hit=locate(image,box) if image else None
        if not hit:
            return None
        color,start=hit
        clean=raw
        if SUFFIX.search(raw):
            text=_read_line(image,box,start)
            if not text and _single_letter(image,box,start,raw):
                text=raw[0]
            # A detected badge alone cannot prove the last punctuation was spurious.
            for i in range(len(raw),0,-1):
                prefix=raw[:i].rstrip()
                if prefix and name_key(prefix)==name_key(text) and (i==len(raw) or SUFFIX.fullmatch(raw[i:])):
                    clean=prefix
                    break
        return dict(color=color,raw=raw,clean=clean)
    except (OSError,RuntimeError,ValueError,IndexError,subprocess.SubprocessError,struct.error,zlib.error):
        return None
