"""Spatially localized second reads of a regularly numbered DESCRIPTION column."""
import base64
import io
import json
import os
import re
import unicodedata
from statistics import median
from PIL import Image,ImageDraw,ImageFont
from fastapi import HTTPException
from .v2_output_shape import object_shape,checked


def locate(words,width,height,count):
    if not 3<=count<=80:return None
    headers=[w for w in words if w[4].upper()=='DESCRIPTION'];
    if len(headers)!=1:return None
    d=headers[0]; h=max(1,d[3]-d[1]);right=[w for w in words if w[4].upper()=='QUANTITY' and abs(w[1]-d[1])<h and w[0]>d[2]]
    if len(right)!=1:return None
    left=[w for w in words if w[2]<d[0] and abs(w[1]-d[1])<h*.4];
    if not left:return None
    seq=max(left,key=lambda w:w[2]); cx=(seq[0]+seq[2])/2
    points={}
    for w in words:
        if w[1]<d[3]-h*.2 or abs((w[0]+w[2])/2-cx)>h or not re.fullmatch('[1-9][0-9]?',w[4]):continue
        i=int(w[4]);
        if i<=count:points.setdefault(i,[]).append((w[1]+w[3])/2)
    pts=[(i,ys[0]) for i,ys in points.items() if len(ys)==1];
    if len(pts)<max(3,count*.75):return None
    step=median((b-a)/(j-i) for i,a in pts for j,b in pts if j>i);start=median(y-(i-1)*step for i,y in pts)
    if not h*.9<step<h*4 or not d[3]-h*.2<start<d[3]+2.5*h:return None
    if sum(abs(start+(i-1)*step-y)<.36*step for i,y in pts)<count*.7:return None
    x1=seq[2]+h*.65;x2=right[0][0]-h*.8
    if x1>=d[0] or x2<=d[2]:return None
    boxes=[(x1,start+(i-.53)*step,x2,start+(i+.48)*step) for i in range(count)]
    return boxes if boxes[-1][3]<=height and x1>=0 and x2<=width else None


def crop_batches(image,boxes,width,height,size=5):
    with Image.open(io.BytesIO(image)) as im:
        sx,sy=im.width/width,im.height/height
        for off in range(0,len(boxes),size):
            crops=[im.crop((round(l*sx),round(t*sy),round(r*sx),round(b*sy))).convert('RGB') for l,t,r,b in boxes[off:off+size]]
            tall=max(c.height for c in crops)+14
            sheet=Image.new('RGB',(max(c.width for c in crops)+85,tall*len(crops)),'white');draw=ImageDraw.Draw(sheet)
            for j,c in enumerate(crops):
                draw.text((4,j*tall+10),str(off+j+1),fill='black',font=ImageFont.load_default(size=28));sheet.paste(c,(80,j*tall+5))
            buf=io.BytesIO();sheet.save(buf,format='PNG');yield off,base64.b64encode(buf.getvalue()).decode()


def resolve_region(full,typhoon,qwen,cpu):
    """One vote per engine. Never equate lookalike digits/letters or use edit distance."""
    compact=lambda v:re.sub(r'\s+','',unicodedata.normalize('NFC',v))
    groups=[[s for s in (full,typhoon) if s],[qwen] if qwen else [],[cpu] if cpu else []]
    def vote(gs):
        hits={}
        for group in gs:
            for key in {compact(s) for s in group}:hits[key]=hits.get(key,0)+1
        winners={k for k,n in hits.items() if n>=2 and n==max(hits.values())}
        if len(winners)==1:return next(s for group in gs for s in group if compact(s) in winners)
        return None
    def parts(s):
        m=re.fullmatch(r'([ก-๙][ก-๙ ]*?)\s*([A-Za-z]{1,8}\s*[0-9][A-Za-z0-9-]*)\s*(.+)',s.strip())
        return m.groups() if m else None
    segments=[[parts(s) for s in group if parts(s)] for group in groups]
    if any(segments):
        tokens=[vote([[seg[i] for seg in group] for group in segments]) for i in range(3)]
        if all(tokens):return ' '.join(tokens)
    return vote(groups)


def read_column(image,spatial,rows,chat,audit=None):
    words,width,height=spatial;boxes=locate(words,width,height,len(rows))
    if not boxes:return False
    sub=object_shape({'rows':{'type':'array','items':object_shape({'no':{'type':'integer'},'description':{'anyOf':[{'type':'string'},{'type':'null'}]}})}})
    for off,img in crop_batches(image,boxes,width,height):
        ids=range(off+1,min(len(rows),off+5)+1)
        # Use two distinct vision readers. Their votes aren't statistically independent.
        readings=[]
        for model in [os.getenv('V2_STRUCTURER','qwen3-vl:8b-instruct'),os.getenv('V2_READER','scb10x/typhoon-ocr1.5-3b:latest')]:
            try:
                prompt='Copy each numbered strip verbatim as a product description in Thai including the entire printed product code, Thai prefix, punctuation and English. Never correct letters, expand abbreviations, or include the left strip number. Return each original number once.'
                raw=chat(model,img,[{'role':'user','content':prompt}],sub); got=checked(sub,json.loads(raw))['rows'];m={x['no']:x['description'] for x in got if x['no'] in ids and sum(y['no']==x['no'] for y in got)==1};readings.append(m)
            except (HTTPException,ValueError,TypeError):readings.append({})
        for i in ids:
            l,t,r,b=boxes[i-1];cpu=' '.join(w[4] for w in sorted(words) if l<(w[0]+w[2])/2<r and t<(w[1]+w[3])/2<b)
            cpu=re.sub(r'^[^ก-๙A-Za-z0-9]+','',cpu);full=rows[i-1]['description'];qwen,typhoon=[m.get(i) for m in readings]
            value=resolve_region(full,typhoon,qwen,cpu);rows[i-1]['description']=value
            if audit is not None:audit.append(dict(no=i,box_normalized=[l/width,t/height,r/width,b/height],full=full,typhoon_crop=typhoon,qwen_crop=qwen,cpu=cpu,description=value,status='corroborated' if value else 'needs_review'))
    return True
