from app.v2_description import resolve_region, locate


def test_separate_evidence_for_code_and_name_not_fuzzy_digits():
    assert resolve_region('ขายซาก AA001 เครื่องมือ', None, 'ขายซาก AA001 เครื่องมึอ', 'ขายซาก AA007 เครื่องมือ')=='ขายซาก AA001 เครื่องมือ'
    assert resolve_region('ขายซาก AA001 เครื่องมือ', None,'ขายซาก AA007 เครื่องมือ','ขายซาก AA008 เครื่องมือ') is None


def test_same_engine_is_not_two_votes():
    assert resolve_region('โต๊ะ','โต๊ะ',None,'') is None
    assert resolve_region('โต๊ะ',None,'โต๊ะ','')=='โต๊ะ'


def test_geometry_without_proven_header_abstains():
    assert locate([],500,700,15) is None
