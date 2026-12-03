from types import SimpleNamespace as NS

import pytest

from app import v2_party_evidence as evidence

SELLER = '0125563025852'
BUYER = '0105550090936'


def party(name, tax_id=None, branch_code=None):
    return NS(name=name, tax_id=tax_id, branch_code=branch_code)


def ground(text, seller=None, buyer=None):
    c = NS(seller=seller or party(None), buyer=buyer or party(None), warnings=[])
    evidence.ground_parties(c, text)
    return c


def test_swapped_model_roles_are_not_evidence_in_unnamed_zones():
    text = (f'Gas Station Ltd\nBangkok 10150\nTax ID: {SELLER}\n'
            f'Haulage Ltd\nBangkok 10600\nTax ID: {BUYER}\nRegistration: 50-1344')
    c = ground(text, party('Haulage Ltd', BUYER, '50-1344'), party('Gas Station Ltd', SELLER, '10150'))
    assert c.seller == c.buyer == party(None)
    assert 'seller.tax_id:unconfirmed' in c.warnings
    assert 'buyer.name:unconfirmed' in c.warnings


def test_recover_local_labeled_ids_even_when_model_roles_are_reversed():
    text = (f'ผู้ขาย: Gas Station Ltd\nเลขประจำตัวผู้เสียภาษีอากร: {SELLER}\n'
            f'Bill to: Haulage Ltd\nTax ID: {BUYER}')
    c = ground(text, party('Haulage Ltd', BUYER), party('Gas Station Ltd', SELLER))
    assert c.seller == party('Gas Station Ltd', SELLER)
    assert c.buyer == party('Haulage Ltd', BUYER)
    assert 'seller.tax_id:corrected' in c.warnings
    assert 'buyer.branch_code:missing' in c.warnings


def test_only_explicit_numeric_branches_are_recovered_without_losing_zeroes():
    c = ground(f'Seller: A Tax ID: {SELLER} Branch code: 00000\n'
               f'ลูกค้า: B\nเลขประจำตัวผู้เสียภาษี: {BUYER}\nรหัสสาขา: 00001',
               party('A', branch_code='001-26-2100-239005'), party('B', branch_code='10150'))
    assert c.seller == party('A', SELLER, '00000')
    assert c.buyer == party('B', BUYER, '00001')


@pytest.mark.parametrize('field', ['Branch: Head office', 'สาขา สำนักงานใหญ่',
    'Policy number: 001-26-2100-239005', 'Registration: 50-1344', 'Bangkok 10150',
    'Branch code: 12345-678', 'Branch code: 00001A', 'Branch code: 1'])
def test_non_codes_do_not_authorize_branch(field):
    c = ground('Seller: A\n' + field, party('A', branch_code='00000'))
    assert c.seller.branch_code is None


def test_insurance_parenthesized_id_belongs_to_named_policyholder_only():
    text = (f'Insurer: North Insurance\nTax ID: 010755000473\nสาขา สำนักงานใหญ่\n'
            f'ชื่อและที่อยู่ผู้เอาประกันภัย\nบริษัท รถขนส่ง จำกัด ({BUYER})\n'
            'กรมธรรม์ประกันภัยเลขที่ 001-26-2100-239005')
    c = ground(text, party('North Insurance', BUYER, '001-26-2100-239005'),
               party('บริษัท รถขนส่ง จำกัด', branch_code='001-26-2100-239005'))
    assert c.seller == party('North Insurance')
    assert c.buyer == party('บริษัท รถขนส่ง จำกัด', BUYER)


def test_unlabelled_second_name_ends_party_scope():
    c = ground(f'Seller: Station Ltd\nOther Ltd\nTax ID: {BUYER}',
               party('Station Ltd', BUYER), party('Other Ltd'))
    assert c.seller == party('Station Ltd')
    assert c.buyer == party(None)


@pytest.mark.parametrize('token', ['0125563025853', '012556302585', '0125563O25852',
    '0125563025852-01', '01255630258520', '0125563 025852'])
def test_invalid_tax_tokens_are_never_repaired(token):
    c = ground(f'Seller Tax ID: {token}', party(None, SELLER))
    assert c.seller.tax_id is None


def test_conflicting_ids_do_not_defer_to_the_model():
    c = ground(f'Buyer Tax ID: {BUYER}\nBuyer Tax ID: {SELLER}', buyer=party(None, BUYER))
    assert c.buyer.tax_id is None


def test_html_cells_are_local_zones_not_a_flat_text_stream():
    c = ground(f'<table><tr><td>Seller: <b>A</b><br>Tax ID: {SELLER}</td>'
               f'<td>Buyer: B<br/>Tax ID: {BUYER}</td></tr>'
               '<tr><td>Branch code: 10150</td></tr></table>', party('A'), party('B'))
    assert c.seller == party('A', SELLER)
    assert c.buyer == party('B', BUYER)


def test_consecutive_column_headings_do_not_identify_the_following_row():
    c = ground(f'Seller\nBuyer\nTax ID: {SELLER}', buyer=party(None, SELLER))
    assert c.buyer.tax_id is None


def test_two_distinct_named_seller_blocks_cannot_form_one_party():
    c = ground(f'Seller: First Ltd\nTax ID: {SELLER}\nSeller: Second Ltd\nBranch: 00101',
               party('First Ltd', SELLER), party('Second Ltd'))
    assert c.seller == party(None)


def test_explicit_seller_block_does_not_need_a_model_name_to_recover_tax_id():
    c = ground(f'Seller: North Station Ltd\nAddress: Bangkok 10150\nTax ID: {SELLER}')
    assert c.seller == party('North Station Ltd', SELLER)


def test_mixed_role_row_never_gives_buyer_branch_to_seller():
    c = ground(f'Seller Tax ID: {SELLER} Buyer Branch code: 00123',
               seller=party(None, SELLER, '00123'))
    assert c.seller.branch_code is None


def test_address_cannot_introduce_a_different_party():
    c = ground(f'Seller: A\nAddress: Buyer B\nTax ID: {BUYER}', party('A', BUYER), party('B'))
    assert c.seller.tax_id is None


def test_role_qualified_field_labels_stand_alone_without_a_name():
    c = ground(f'เลขประจำตัวผู้เสียภาษีอากรของผู้ขาย: {SELLER}\n'
               f'Buyer’s Tax ID: {BUYER}\nรหัสสาขาของผู้ซื้อ: 00002')
    assert c.seller == party(None, SELLER)
    assert c.buyer == party(None, BUYER, '00002')


def test_qualified_field_does_not_assign_next_unqualified_field_to_the_same_party():
    c = ground(f'Seller Tax ID: {SELLER}\nBranch code: 12345')
    assert c.seller == party(None, SELLER)


def test_interleaved_insurance_premium_before_named_policyholder():
    text = (f'ซื่อและที่อยูผู้เอาประกันภัย\n47,237.00 บาท\n'
            f'บริษัท ขนส่ง จำกัด ({BUYER})\nกรมธรรม์ประกันภัยเลขที่ 001-26-2100-239005')
    c = ground(text, party('North Insurance', BUYER), party('บริษัท ขนส่ง จำกัด', BUYER))
    assert c.seller == party(None)
    assert c.buyer == party('บริษัท ขนส่ง จำกัด', BUYER)


def test_interleaved_premium_does_not_authorize_unattached_tax_field():
    c = ground(f'ชื่อและที่อยู่ผู้เอาประกันภัย\n47,237.00 บาท\nTax ID: {SELLER}')
    assert c.buyer.tax_id is None
