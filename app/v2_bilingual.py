"""Fast path for explicitly labelled Thai/English numbered sales-invoice tables."""
import html
import re
from decimal import Decimal
from app.v2_item_evidence import recover_item_evidence


def detect(words):
    text=' '.join(w[4].upper() for w in words)
    return all(k in text for k in ('INVOICE','DESCRIPTION','QUANTITY','AMOUNT')) and ('SOLD' in text or 'ผู้ซื้อ' in text)


def build(text,words):
    from app.invoice_v2 import Candidate, Party, plain, valid_id
    if not detect(words):return None
    rows=recover_item_evidence(text)
    if not rows or any(not r.cells or r.cells[0]!=str(i) or r.line['quantity'] is None for i,r in enumerate(rows,1)):return None
    visible=plain(text)
    def get(p):
        m=re.search(p,visible,re.I);return m[1] if m else None
    money=r'\s*[:：]?\s*([\d,]+\.\d{2})(?!\d)'
    net=get(r'AFTER DISCOUNT'+money); vat=get(r'VAT\s+\d+(?:\.\d+)?\s*%'+money); total=get(r'GRAND TOTAL'+money)
    if not all((net,vat,total)):return None
    dec=lambda x:Decimal(x.replace(',','')); charged=[r.line['amount'] for r in rows if 'printed_free_item' not in r.warnings]
    if None in charged or not charged or sum(charged)!=dec(net) or dec(net)+dec(vat)!=dec(total):return None
    number=get(r'เลขที่\s+([A-Za-z0-9/-]+)\s+NO\.');date=get(r'วันที่\s+DATE\s+(\d{2}/\d{2}/\d{4})');
    if not number or not date:return None
    # Issuer letterhead before SOLD TO, on a separate line from the tax-ID label.
    head=visible.split('นามผู้ซื้อ',1)[0]; corp=re.search(r'([A-Z][A-Z &.,-]{3,100}CO\.,\s*LTD\.)',head)
    buyer=get(r'นามผู้ซื้อ\s+(.{1,90}?)\s+SOLD TO');ids=get(r'SOLD TO.*?เลขประจำตัวผู้เสียภาษีอากร\s+([0-9 ]{13,23})(?=\s+เลขที่)');bid=ids.replace(' ','') if ids else None
    anchors=[w for w in words if 'ผู้เสียภาษี' in w[4]]; buyers=[w for w in words if 'ผู้ซื้อ' in w[4] or w[4].upper()=='SOLD']; issuer_ids=set()
    if buyers:
        cutoff=min(w[1] for w in buyers)
        for a in anchors:
            if a[1]>=cutoff:continue
            h=max(4,a[3]-a[1]);issuer_ids.update(w[4] for w in words if w[1]<cutoff and abs(w[1]-a[1])<=2*h and a[0]<w[0]<a[2]+18*h and valid_id(w[4]))
    sid=next(iter(issuer_ids)) if len(issuer_ids)==1 else None
    seller=Party(name=corp[1].strip() if corp else None,tax_id=sid if corp else None,branch_code=None);buyer=Party(name=buyer,tax_id=bid if valid_id(bid) else None,branch_code=None)
    extra='';
    for role,p in [('Seller',seller),('Buyer',buyer)]:
        if p.name:extra+='\n'+role+': '+html.escape(p.name)+((' Tax ID: '+p.tax_id) if p.tax_id else '')+'\n'
    # Keep literal ID grouping in transcript; the additional labels express only roles proven above.
    c=Candidate(doc_type='tax_invoice_sell',number=number,date=date,seller=seller,buyer=buyer,items=[],subtotal_net=float(dec(net)),vat_amount=float(dec(vat)),total_amount=float(dec(total)),warnings=['bilingual_table_ocr_review','verify_copy_status_and_item_codes'])
    return c,text+'\n'+extra
