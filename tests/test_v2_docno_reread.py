import io, json
from PIL import Image
from app.v2_shaped_extract import reread_doc_number


def _png():
    b=io.BytesIO();Image.new('RGB',(200,300),'white').save(b,format='PNG');return b.getvalue()


def _chat(answer,calls):
    def chat(model,img,messages,schema=None,**k):
        calls.append(messages);return json.dumps({'document_number':answer})
    return chat


def test_t_to_i_accepted_only_for_first_letter():
    calls=[];rec={'document_number':'TV690230'}
    notes=reread_doc_number(rec,_png(),_chat('IV690230',calls))
    assert rec['document_number']=='IV690230' and notes[0]['reason']=='document_number_t_to_i_reread_from_crop' and len(calls)==1


def test_nested_ar_style_field_and_spaces():
    rec={'document':{'doc_no':'TV 690231'}}
    reread_doc_number(rec,_png(),_chat('IV690231',[]))
    assert rec['document']['doc_no']=='IV 690231'


def test_other_changes_keep_original():
    for got in ('TV690230','IV690231','JV690230',None,'IIV690230'):
        rec={'document_number':'TV690230'}
        assert reread_doc_number(rec,_png(),_chat(got,[]))==[] and rec['document_number']=='TV690230'


def test_not_t_prefixed_is_not_reread():
    calls=[]
    for v in ('IV690229','PJ2026070129','ต26000013009705','',None):
        assert reread_doc_number({'document_number':v},_png(),_chat('IV1',calls))==[]
    assert calls==[]


def test_genuine_t_prefix_unchanged():
    rec={'document_number':'TI2607-02760'}
    assert reread_doc_number(rec,_png(),_chat('TI2607-02760',[]))==[] and rec['document_number']=='TI2607-02760'


def test_chat_failure_keeps_original():
    def boom(*a,**k):raise ValueError('x')
    rec={'document_number':'TV1'}
    assert reread_doc_number(rec,_png(),boom)==[] and rec['document_number']=='TV1'
