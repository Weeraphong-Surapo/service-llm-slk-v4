"""Evidence-directed literal scalar reads. No model-result cache or page-specific values."""
import base64
import html
import io
import json
import math
import os
import re
import unicodedata
from decimal import Decimal
from PIL import Image
from fastapi import HTTPException
import pymupdf
from .v2_output_shape import checked, object_shape

MONEY=r'(?<![\d.,-])-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.[0-9]{2}(?![\d.,])'
LABELS={'grand_total':('grand total','net total','net amount','total amount including vat','จำนวนเงินรวมทั้งสิ้น','จำนวนเงินทั้งสิ้น','จำนวนเงินรวมทั้งสิน','ยอดเงินสุทธิ','ยอดรวมสุทธิ','รวมเงินทั้งสิ้น','รวมทั้งสิ้น','รวมทั้งสิน'),
        'document_number':('invoice number','invoice no.','invoice no','เลขที่ใบกำกับภาษี','เลขที่เอกสาร')}
ALIASES={'invoice_number':'document_number','doc_no':'document_number'}


def folded(s):return ''.join(unicodedata.normalize('NFKC',s).casefold().split())


def primitive(s):return s.get('anyOf',[s])[0].get('type')


def target_keys(schema):
    keys={k:ALIASES.get(k,k) for k in schema.get('properties',{})}
    if not keys or any(v not in LABELS or primitive(schema['properties'][k])!=('number' if v=='grand_total' else 'string') or 'anyOf' not in schema['properties'][k] for k,v in keys.items()):return None
    return keys


def labelled(lines,key):
    vals=set();aliases=sorted(LABELS[key],key=len,reverse=True)
    for line in lines:
        line=unicodedata.normalize('NFKC',line); norm=folded(line)
        for label in aliases:
            idx=norm.rfind(folded(label))
            if idx<0:continue
            tail=norm[idx+len(folded(label)):].strip(':：= ')
            if key=='grand_total':
                m=re.fullmatch('('+MONEY+r')(?:บาท|thb|baht)?',tail)
                if m:vals.add(Decimal(m[1].replace(',','')))
            else:
                m=re.search(re.escape(label)+r'\s*[:：#]?\s*([A-Z0-9][A-Z0-9/-]*[0-9][A-Z0-9/-]*)\s*$',line,re.I)
                if m:vals.add(m[1])
    return vals.pop() if len(vals)==1 else None


def totals_in_rows(lines):
    v=labelled(lines,'grand_total');return {'grand_total':v} if v is not None else {}


def native_record(page,schema):
    # No hidden OCR overlay, page-sized image, visual/signature field or conflicting value.
    if page.rotation or page.get_image_info() or page.get_drawings() or list(page.annots() or ()) or list(page.widgets() or ()):return None
    if any(span['type']!=0 or span.get('opacity',1)<.95 for span in page.get_texttrace()):return None
    words=page.get_text('words',sort=True);lines={}
    for x,y,r,b,w,block,line,_ in words:
        if '\ufffd' in w or x<0 or y<0 or r>page.rect.width+1 or b>page.rect.height+1:return None
        lines.setdefault((block,line),[]).append((x,w))
    lines=[' '.join(v for _,v in sorted(row)) for row in lines.values()];out={}
    for k,s in schema['properties'].items():
        typ=primitive(s); ck=ALIASES.get(k,k); val=None
        if ck in LABELS:val=labelled(lines,ck)
        if val is None:
            hits=[m[1].strip() for text in lines if (m:=re.fullmatch(re.escape(k.replace('_',' '))+r'\s*[:：]\s*(.{1,160})',text,re.I))];
            if len(set(hits))!=1:return None
            val=hits[0]
        if typ=='string' and isinstance(val,str):out[k]=val
        elif typ in ('number','integer') and re.fullmatch(r'-?(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?',str(val)):
            n=Decimal(str(val).replace(',',''));out[k]=int(n) if n==int(n) else float(n)
            if typ=='integer' and not isinstance(out[k],int):return None
        else:return None
    return checked(schema,out) if out else None


def sources(raw,images,schema):
    if not raw.startswith(b'%PDF-'):
        for im in images(raw):yield None,im
        return
    with pymupdf.open(stream=raw,filetype='pdf') as doc:
        if doc.needs_pass or not 1<=len(doc)<=20:raise ValueError('invalid_document')
        for p in doc:
            if math.ceil(p.rect.width*250/72)*math.ceil(p.rect.height*250/72)>14_000_000:raise ValueError('page_pixel_limit')
            native=native_record(p,schema)
            yield (native,None) if native is not None else (None,p.get_pixmap(dpi=250,alpha=False).tobytes('png'))


def label_region(spatial,key):
    words,w,h=spatial; hits=[]
    for a in words:
        if key=='grand_total' and a[1]<.32*h:continue
        height=max(3,a[3]-a[1]); cy=(a[1]+a[3])/2
        nearby=sorted((b for b in words if abs((b[1]+b[3])/2-cy)<height*.65 and b[0]>=a[0]-1),key=lambda b:b[0]);
        for n in range(1,min(len(nearby),5)+1):
            t=folded(' '.join(x[4] for x in nearby[:n])).strip(':：');
            if t not in {folded(k) for k in LABELS[key]}:continue
            right=min(w,a[0]+max(.4*w,height*40));box=(max(0,a[0]-3*height),max(0,a[1]-4*height),right,min(h,a[3]+4*height));hits.append((cy,box));break
    if not hits:return None
    # Multiple summary locations are ambiguous; adjacent bilingual headings are OK.
    if max(x[0] for x in hits)-min(x[0] for x in hits)>.06*h:return None
    return (min(x[1][0] for x in hits),min(x[1][1] for x in hits),max(x[1][2] for x in hits),max(x[1][3] for x in hits))


def summary_band(spatial):
    # This is a search region, not an assignment of a value to a field. The reader
    # must still identify a printed final-total label inside the region.
    words,w,h=spatial
    labels=[a for a in words if a[0]>.48*w and .49*h<a[1]<.91*h and re.search(r'รวม|ภาษี|สุทธิ|total|amount|vat|tax|discount',a[4],re.I)]
    if not labels:return None
    return (max(0,min(a[0] for a in labels)-w*.08), max(0,min(a[1] for a in labels)-h*.05),w,min(h,max(a[3] for a in labels)+h*.09))


def row_lines(text):
    text=re.sub(r'</tr\s*>|<br\s*/?>','\n',text,flags=re.I)
    return [html.unescape(re.sub(r'<[^>]+>',' ',s)) for s in text.splitlines()]


def crop_image(im,box,spatial):
    _,w,h=spatial
    with Image.open(io.BytesIO(im)) as source:
        sx,sy=source.width/w,source.height/h;l,t,r,b=box;region=source.crop((int(l*sx),int(t*sy),math.ceil(r*sx),math.ceil(b*sy)));region.thumbnail((1600,1600));buf=io.BytesIO();region.save(buf,format='PNG');return base64.b64encode(buf.getvalue()).decode()


def narrow(im,keys,spatial,transcribe,chat):
    vals={}; stats={'route':'targeted_scan','reader_calls':0,'fallback_calls':0};whole=None
    for key in set(keys.values()):
        box=label_region(spatial,key)
        if key=='grand_total' and not box:
            box=summary_band(spatial)
            if not box and spatial[0]:
                # Broad lower-page SEARCH strip; never assign from its position alone.
                _,w,h=spatial;box=(0,h*.45,w,h)
        if box:img=crop_image(im,box,spatial)
        else:
            with Image.open(io.BytesIO(im)) as page:
                page.thumbnail((1600,1600));buf=io.BytesIO();page.save(buf,format='PNG');img=base64.b64encode(buf.getvalue()).decode()
        try:
            if box or whole is None:
                stats['reader_calls']+=1;text=transcribe(img)
                if not box:whole=text
            else:text=whole
            val=labelled(row_lines(text),key)
            # A corroborating CPU token must be in a localized label region;
            # presence anywhere on the page does not establish the field.
            cpu=[x[4] for x in spatial[0] if box and box[0]<=x[0]<=box[2] and box[1]<=x[1]<=box[3]]
            tokens={Decimal(m.replace(',','')) for s in cpu for m in re.findall(MONEY,s)} if key=='grand_total' else set(cpu)
            if val is not None and val in tokens:vals[key]=val;continue
            if not box:vals[key]=None;continue
            stats['fallback_calls']+=1
            sub=object_shape({'value':{'anyOf':[{'type':'string'},{'type':'null'}]}})
            response=checked(sub,json.loads(chat(os.getenv('V2_STRUCTURER','qwen3-vl:8b-instruct'),img,[{'role':'user','content':'Read ONLY '+key+' from the labelled cell. Return literal printed value, no currency suffix. No calculations. If ambiguous use null.'}],sub)))['value']
            if key=='grand_total':response=Decimal(response.replace(',','')) if response and re.fullmatch(MONEY,response) else None
            # Without a text-labelled reader result, corroborate the final value
            # using separate cells for net and VAT as well as the printed amount.
            reconciled=isinstance(response,Decimal) and response in tokens and any(n>0 and n<response and response-n in tokens and abs((response-n)-n*Decimal('.07'))<=Decimal('.01') for n in tokens)
            vals[key]=response if response is not None and (response==val or (val is None and reconciled)) else None
        except (ValueError,TypeError):vals[key]=None
        except HTTPException as e:
            if e.status_code not in (502,):raise
            vals[key]=None
    return {k:float(vals[v]) if isinstance(vals.get(v),Decimal) else vals.get(v) for k,v in keys.items()},stats
