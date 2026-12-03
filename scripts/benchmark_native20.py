"""Check adaptive native extraction via a 20-page file with known distinct values."""
from pathlib import Path
import pymupdf
import httpx
import json
import argparse
import time


def main():
    p=argparse.ArgumentParser();p.add_argument('endpoint');p.add_argument('--host');p.add_argument('--out',required=True);args=p.parse_args()
    with pymupdf.open() as doc:
        expected=[]
        for i in range(1,21):
            pg=doc.new_page();ref=f'QA-{i:04d}'; count=(i-1)*3
            pg.insert_text((36,60),'EQUIPMENT REGISTER');pg.insert_text((36,100),'Asset ID: '+ref);pg.insert_text((36,140),f'Defects: {count}')
            expected.append({'asset_id':ref,'defects':count})
        raw=doc.tobytes()
    start=time.monotonic();r=httpx.post(args.endpoint,headers={'Host':args.host} if args.host else {},files={'file':('native-20.pdf',raw,'application/pdf')},data={'speed':'adaptive','include_evidence':'true','prompt':'Copy literal fields. Requested JSON structure: {"asset_id":string|null,"defects":integer|null}'},timeout=600); duration=time.monotonic()-start;r.raise_for_status();j=r.json();assert j['result']==expected;assert all(x['route']=='native_text' for x in j['page_routes']);result={'elapsed_seconds':round(duration,3),'correct':sum(a[k]==b[k] for a,b in zip(j['result'],expected) for k in a),'wrong':0,'null':0,**j};Path(args.out).write_text(json.dumps(result,indent=2));print('native-20',result['elapsed_seconds'],result['correct'])


if __name__=='__main__':main()
