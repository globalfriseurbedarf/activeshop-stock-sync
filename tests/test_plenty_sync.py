import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from decimal import Decimal
import plenty_sync as sync

class FakePlenty:
    def __init__(self, apply=True):
        self.apply = apply
        self.stock = {10:250, 11:3, 12:14, 13:99, 14:50}
        self.writes = []
        self.variants = [{'id':10,'number':'148023'},{'id':11,'number':'123'},
                         {'id':12,'number':'same'},{'id':13,'number':'not-in-feed'},
                         {'id':14,'number':'0001'},{'id':15,'number':'new'}]
    def request(self, method, path, **kwargs):
        if method == 'GET': return {'id':2,'name':'Active Shop'}
        assert method == 'PUT' and path == '/rest/stockmanagement/warehouses/2/stock/correction'
        for p in kwargs['json']['corrections']:
            self.writes.append(p)
            if self.apply: self.stock[p['variationId']] = p['quantity']
    def pages(self, path):
        if path == '/rest/items/variations': yield from self.variants
        elif path.endswith('/stock/storageLocations'):
            for vid,qty in self.stock.items():
                yield {'warehouseId':2,'variationId':vid,'storageLocationId':0,'quantity':qty,'batch':'','bestBeforeDate':''}
        elif path.endswith('/stock'):
            for vid,qty in self.stock.items():
                if qty != 0: yield {'warehouseId':2,'variationId':vid,'stockPhysical':qty}
        else: raise AssertionError(path)

class PlentyTests(unittest.TestCase):
    def run_sync(self, client, feed, dry_run=False):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'report.csv'
            rows=sync.synchronize(client,feed,2,dry_run=dry_run,report_path=path)
            self.assertTrue(path.is_file())
            return {row['sku']:row for row in rows}
    def test_250_to_zero_absolute_and_verify(self):
        client=FakePlenty()
        rows=self.run_sync(client,{'148023':0,'123':250,'same':14,'0001':500,'new':9,'missing':0})
        self.assertEqual(client.writes[0], {'variationId':10,'warehouseId':2,'quantity':0,'storageLocationId':0,'reasonId':301})
        self.assertEqual(client.stock[10],0)
        self.assertEqual(client.stock[11],250)
        self.assertEqual(client.stock[14],500)
        self.assertEqual(client.stock[15],9)
        self.assertEqual(client.stock[13],99)
        self.assertEqual(rows['148023']['status'],'GUNCELLENDI_DOGRULANDI')
        self.assertEqual(rows['148023']['verified_qty'],'0')
        self.assertEqual(rows['same']['status'],'STOK_AYNI')
        self.assertEqual(rows['missing']['status'],'PLENTY_SKU_BULUNAMADI')
    def test_dry_run_never_writes(self):
        client=FakePlenty(); rows=self.run_sync(client,{'148023':0},True)
        self.assertFalse(client.writes); self.assertEqual(client.stock[10],250)
        self.assertEqual(rows['148023']['status'],'DRY_RUN_GUNCELLENECEK')
    @patch.object(sync.time,'sleep')
    def test_http_success_without_real_stock_change_is_error(self, _sleep):
        client=FakePlenty(apply=False); rows=self.run_sync(client,{'148023':0})
        self.assertEqual(rows['148023']['status'],'HATA_STOK_DOGRULAMA')
        self.assertEqual(rows['148023']['verified_qty'],'250')
    def test_duplicate_variation_numbers_not_updated(self):
        client=FakePlenty(); client.variants.append({'id':99,'number':'148023'})
        rows=self.run_sync(client,{'148023':0}); self.assertFalse(client.writes)
        self.assertEqual(rows['148023']['status'],'HATA_YINELENEN_VARIANT_NUMARASI')
    def test_multiple_nonempty_storage_locations_refuse_unsafe_write(self):
        with self.assertRaises(RuntimeError):
            sync.build_correction(10,2,0,Decimal(250),[
                {'storageLocationId':1,'quantity':100},{'storageLocationId':2,'quantity':150}])
    def test_fixed_warehouse_default_and_override_rejection(self):
        for value in ('', '2'):
            with patch.dict('os.environ', {'PLENTY_WAREHOUSE_ID': value}):
                self.assertEqual(sync.active_shop_warehouse(), 2)
        for value in ('1', '128', '7', 'invalid'):
            with patch.dict('os.environ', {'PLENTY_WAREHOUSE_ID': value}):
                with self.assertRaises(RuntimeError): sync.active_shop_warehouse()

    def test_other_warehouses_rejected_before_api_request(self):
        client = FakePlenty()
        for warehouse in (1, 128, 7):
            with patch.object(client, 'request') as req:
                with self.assertRaises(RuntimeError):
                    sync.synchronize(client, {'148023': 0}, warehouse)
                req.assert_not_called()
        self.assertFalse(client.writes)

    def test_wrong_warehouse_name_rejected(self):
        client = FakePlenty()
        with patch.object(client, 'request', return_value={'id': 2, 'name': 'Other Lager'}) as req:
            with self.assertRaises(RuntimeError): self.run_sync(client, {'148023': 0})
            self.assertEqual(req.call_count, 1)
        self.assertFalse(client.writes)

    def test_pagination_all_pages(self):
        client=sync.PlentyClient('https://example.com','test','test')
        with patch.object(client,'request',side_effect=[
            {'page':1,'isLastPage':False,'entries':[{'id':i} for i in range(250)]},
            {'page':2,'isLastPage':False,'entries':[{'id':i} for i in range(250,500)]},
            {'page':3,'isLastPage':True,'entries':[{'id':500}]}]) as req:
            self.assertEqual(len(list(client.pages('/rest/items/variations'))),501)
            self.assertEqual(req.call_count,3)

if __name__=='__main__': unittest.main()
