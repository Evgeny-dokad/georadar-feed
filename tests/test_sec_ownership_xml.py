"""Synthetic schema fixtures; never live SEC evidence."""
import unittest
from datetime import datetime,timezone
from collectors.sec_ownership_xml import normalize_form4, normalize_13f

NOW=datetime(2026,12,28,21,tzinfo=timezone.utc)
AT="2026-12-28T19:00:00Z"
CIK="0000123456"; ACC="0000999999-26-000001"
FOLDER="https://www.sec.gov/Archives/edgar/data/123456/000099999926000001/"
def header(form,role,period,filing):
    return {"cik":CIK,"accession":ACC,"form":form,"observed":period,"published":filing,
            "url":FOLDER+ACC+"-index-headers.html",
            "sec_meta":{"role":role,"report_period":period,"filing_date":filing,"retrieved_at":AT,"amendment":form.endswith("/A")}}
FORM4=b"""<ownershipDocument><documentType>4</documentType><periodOfReport>2026-12-21</periodOfReport>
<issuer><issuerCik>0000123456</issuerCik><issuerTradingSymbol>NOTICKER</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>0000654321</rptOwnerCik></reportingOwnerId></reportingOwner>
<nonDerivativeTable><nonDerivativeTransaction><securityTitle><value>Common stock</value></securityTitle>
<transactionDate><value>2026-12-21</value></transactionDate><transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1234.5678</value></transactionShares>
<transactionPricePerShare><value>12.345678901234</value><footnoteId id="F1"/></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
</nonDerivativeTransaction></nonDerivativeTable><derivativeTable><derivativeTransaction/></derivativeTable></ownershipDocument>"""
COVER=b"""<edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler"><headerData><submissionType>13F-HR</submissionType>
<filerInfo><filer><credentials><cik>0000123456</cik></credentials></filer><periodOfReport>09-30-2026</periodOfReport></filerInfo></headerData>
<formData><coverPage><reportCalendarOrQuarter>09-30-2026</reportCalendarOrQuarter></coverPage>
<summaryPage><tableEntryTotal>2</tableEntryTotal><tableValueTotal>12346</tableValueTotal><isConfidentialOmitted>true</isConfidentialOmitted></summaryPage>
</formData></edgarSubmission>"""
TABLE=b"""<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
<infoTable><nameOfIssuer>Example Retail</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>111111111</cusip><value>12345</value>
<shrsOrPrnAmt><sshPrnamt>10</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
<investmentDiscretion>SOLE</investmentDiscretion><votingAuthority><Sole>10</Sole><Shared>0</Shared><None>0</None></votingAuthority></infoTable>
<infoTable><nameOfIssuer>Example Retail</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>111111111</cusip><value>1</value>
<shrsOrPrnAmt><sshPrnamt>1</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt><putCall>Call</putCall>
<investmentDiscretion>DFND</investmentDiscretion><otherManager>1</otherManager><votingAuthority><Sole>0</Sole><Shared>1</Shared><None>0</None></votingAuthority></infoTable>
</informationTable>"""
class SecOwnershipTests(unittest.TestCase):
    def form4(self, raw=FORM4, **opts):
        h=opts.pop("header",header("4","issuer","2026-12-21","2026-12-23"))
        kw=dict(url=FOLDER+"ownership.xml",received_at=AT,now=NOW);kw.update(opts)
        return normalize_form4(h,raw,**kw)
    def holdings(self, cover=COVER, table=TABLE, **opts):
        h=opts.pop("header",header("13F-HR","filer","2026-09-30","2026-11-10"))
        kw=dict(cover_url=FOLDER+"primary_doc.xml",table_url=FOLDER+"infotable.xml",cover_received_at=AT,table_received_at=AT,now=NOW);kw.update(opts)
        return normalize_13f(h,cover,table,**kw)
    def test_form4_fraction_footnote_no_inference(self):
        r=self.form4(); row=r["transactions"][0]
        self.assertEqual(row["shares_decimal"],"1234.5678")
        self.assertEqual(row["reported_price_per_share_decimal"],"12.345678901234")
        self.assertTrue(row["footnote_qualified"])
        self.assertIsNone(row["ticker"]);self.assertIsNone(row["price_currency"])
        self.assertEqual(r["derivative_transactions_omitted"],1)
        self.assertNotIn("0000654321",str(r))
    def test_form4_unknown_price_is_null(self):
        raw=FORM4.replace(b"<value>12.345678901234</value>",b"")
        self.assertIsNone(self.form4(raw)["transactions"][0]["reported_price_per_share_decimal"])
    def test_form4_header_mismatch(self):
        for raw in [FORM4.replace(b"0000123456",b"0000123457"),FORM4.replace(b"<documentType>4<",b"<documentType>4/A<"),FORM4.replace(b"<periodOfReport>2026-12-21",b"<periodOfReport>2026-12-20")]:
            with self.assertRaises(ValueError): self.form4(raw)
    def test_reject_future_transaction(self):
        with self.assertRaises(ValueError): self.form4(FORM4.replace(b"<transactionDate><value>2026-12-21",b"<transactionDate><value>2026-12-24"))
    def test_reject_xml_entity(self):
        with self.assertRaises(ValueError): self.form4(b'<!DOCTYPE ownershipDocument [<!ENTITY x "1">]>'+FORM4)
    def test_reject_utf16(self):
        with self.assertRaises(ValueError): self.form4(FORM4.decode().encode("utf-16"))
    def test_reject_bad_archive(self):
        with self.assertRaises(ValueError): self.form4(url=FOLDER.replace("26000001","26000002")+"ownership.xml")
    def test_holdings_same_cusip_distinct_discretion_option(self):
        r=self.holdings();self.assertEqual(len(r["holdings"]),2)
        self.assertEqual(r["reported_table_value_usd_decimal"],"12346")
        self.assertEqual(r["holdings"][1]["put_call"],"Call")
        self.assertIsNone(r["holdings"][1]["issuer_cik"])
        self.assertTrue(r["confidential_omitted"])
        self.assertFalse(r["coverage_complete"])
    def test_holdings_wrong_filer_period_form(self):
        for raw in [COVER.replace(b"0000123456",b"0000123457"),COVER.replace(b"09-30-2026",b"06-30-2026"),COVER.replace(b"13F-HR",b"13F-HR/A")]:
            with self.assertRaises(ValueError): self.holdings(raw)
    def test_holdings_summary_total_count(self):
        for raw in [COVER.replace(b"<tableEntryTotal>2",b"<tableEntryTotal>3"),COVER.replace(b"<tableValueTotal>12346",b"<tableValueTotal>12347")]:
            with self.assertRaises(ValueError): self.holdings(raw)
    def test_old_value_units_rejected(self):
        with self.assertRaises(ValueError): self.holdings(header=header("13F-HR","filer","2022-09-30","2022-11-10"))
    def test_holdings_mismatched_folder(self):
        with self.assertRaises(ValueError): self.holdings(table_url=FOLDER.replace("26000001","26000002")+"infotable.xml")
    def test_duplicate_file_rejected(self):
        with self.assertRaises(ValueError): self.holdings(table_url=FOLDER+"primary_doc.xml")
    def test_holdings_wrong_namespace(self):
        with self.assertRaises(ValueError): self.holdings(table=TABLE.replace(b"thirteenf/informationtable",b"wrong"))
    def test_holdings_nonnumeric_value_rejected(self):
        with self.assertRaises(ValueError): self.holdings(table=TABLE.replace(b"<value>12345",b"<value>NaN"))
    def test_duplicate_element_rejected(self):
        with self.assertRaises(ValueError): self.form4(FORM4.replace(b"<documentType>4</documentType>",b"<documentType>4</documentType><documentType>4</documentType>"))
if __name__=="__main__": unittest.main()
