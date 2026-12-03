import io,json
from PIL import Image
from app.v2_shaped_extract import extract_shaped
from app.v2_output_shape import requested_shape


def test_fast_mode_combines_description_check_with_header(monkeypatch):
    import app.v2_shaped_extract as m
    rows=[dict(no=1,description='โต๊ะ'),dict(no=2,description='ตู้')]
    monkeypatch.setattr(m,'item_cells',lambda *a:rows)
    import app.v2_local_ocr as loc
    monkeypatch.setattr(loc,'words_for',lambda _: ([],10,10));calls=[]
    def chat(model,img,messages,schema):
        calls.append(schema);return json.dumps({'number':'A1','_ocr_description_reads':[{'no':2,'description':'อื่น'},{'no':1,'description':'โต๊ะ'}]})
    im=io.BytesIO();Image.new('RGB',(32,32)).save(im,format='PNG')
    _,schema=requested_shape('Requested JSON structure: {"number":string,"items":[{"no":integer,"description":string|null}]}')
    r=extract_shaped(b'','copy',schema,lambda _:[im.getvalue()],lambda _:'transcript',chat,fast=True,include_evidence=True)
    assert len(calls)==1 and r['result']=={'number':'A1','items':[{'no':1,'description':'โต๊ะ'},{'no':2,'description':None}]}
    assert len(r['description_audit'][0]['rows'])==2
