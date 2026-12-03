"""Independent CPU OCR to corroborate IDs and locate a narrowly bounded item crop."""
import os
import re
from statistics import median
import pymupdf


def words_for(png):
    pix=pymupdf.Pixmap(png)
    with pymupdf.open(stream=pix.pdfocr_tobytes(language='tha+eng',tessdata=os.getenv('V2_TESSDATA','/opt/v2-tessdata')),filetype='pdf') as doc:
        p=doc[0];return p.get_text('words'),p.rect.width,p.rect.height


def valid(n):
    return len(n)==13 and (11-sum(int(k)*(13-i) for i,k in enumerate(n[:12]))%11)%10==int(n[-1])


def one_edit(a,b):
    if len(a)>len(b): return one_edit(b,a)
    if len(a)==len(b): return sum(x!=y for x,y in zip(a,b))==1
    return len(b)==len(a)+1 and any(b[:i]+b[i+1:]==a for i in range(len(b)))


TAX=r'(?:tax\s*(?:payer\s*)?id|ผู้เสียภาษี|ภาษี(?:อากร)?|ประจำตัว|ประจําตัว)'

def corroborate_id(text, words):
    candidates=set()
    for x,y,r,b,t,*_ in words:
        for m in re.finditer(r'(?<!\d)[0-9]{13}(?!\d)',t):
            n=m.group();h=b-y
            left=' '.join(v[4] for v in words if 0<=x-v[2]<=10*h and abs((v[1]+v[3]-y-b)/2)<.55*h)
            if valid(n) and re.search(TAX,left+' '+t[:m.start()],re.I): candidates.add(n)
    changes={}
    def replace(m):
        prefix,old=m.groups();pool=[n for n in candidates if one_edit(n,old)]
        if valid(old) or len(pool)!=1:return m.group()
        changes[old]=pool[0];return prefix+pool[0]
    return re.sub('('+TAX+r'(?:\s|[:.]|<br\s*/?>){0,12})([0-9]{12,14})(?!\d)',replace,text,flags=re.I),changes


def item_box(words,width,height):
    # Bound by the printed product/header; never hunt for an amount near a total.
    products=[w for w in words if re.search(r'(?:diesel|beesel)',w[4],re.I)]
    heads=[w for w in words if re.search(r'ราคา.{0,4}ต่อ.{0,3}น่วย|unit\s*price',w[4],re.I)]
    if len(products)==1:
        anchor=products[0];h=max(4,min(anchor[3]-anchor[1],height*.017)); y=anchor[1];lo=y-3.8*h;hi=y+max(3.15*h, height*.026)
    elif not products and len(heads)==1:
        anchor=heads[0];h=max(5,min(anchor[3]-anchor[1],height*.018)); y=anchor[1];lo=y-h;hi=y+6*h
    else:return None
    band=[w for w in words if lo<=(w[1]+w[3])/2<=hi];
    if not band:return None
    return (max(0,min(w[0] for w in band)-2*h),max(0,lo),min(width,max(w[2] for w in band)+2*h),min(height,hi))
