import pytest
from app.v2_output_shape import requested_shape, checked


def test_nested_shape_from_prompt_and_strict_values():
    _,s=requested_shape('อ่านฟอร์ม โครงสร้าง JSON ที่ต้องการ: {"items":[{"id": string | null,"n":number | null}],"tags":string[]}')
    good={'items':[{'id':'001','n':0}],'tags':[]}
    assert checked(s,good)==good
    with pytest.raises(ValueError):checked(s,{'items':[{'id':1,'n':False}],'tags':[]})
    assert requested_shape('read the text verbatim') is None


def test_rejects_conflicting_shape_keys_and_trailing_code():
    for schema in ['{"x": number,"x":string}','{"x": string} eval(1)','{"x": [[[[[[[[[[string]]]]]]]]]]}']:
        with pytest.raises(ValueError):requested_shape('โครงสร้าง JSON ที่ต้องการ: '+schema)
