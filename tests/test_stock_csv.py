import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import stock_sync as sync

HEADER = 'sku;EAN;name;description;category;weight;qty;price;tax;brand;images\n'
COLS = HEADER.strip().split(';')

def csv_text(*pairs):
    return HEADER + ''.join(f'{sku};123;Test;Description;Category;2.4;{qty};45.93;23%;GLOW;https://example.com/img.jpg\n' for sku, qty in pairs)

class StockCsvTests(unittest.TestCase):
    def test_local_csv_is_authoritative_even_when_online_available(self):
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / 'b2b-de.csv'
            file.write_text(csv_text(('105379',19),('108616',4),('148023',0)), encoding='utf-8')
            with patch.object(sync, 'FALLBACK_FEED_PATH', str(file)), \
                 patch.object(sync, 'FEED_SOURCE_MODE', 'local_only'), \
                 patch.object(sync.requests, 'get', side_effect=AssertionError('Online request must not run')):
                df = sync.download_feed()
            self.assertEqual(sync.build_feed_stock_map(df), {'105379':19,'108616':4,'148023':0})

    def test_more_than_300_products_not_truncated(self):
        df = sync._parse_feed_bytes(csv_text(*[(str(100000+i), i) for i in range(505)]).encode(), 'test')
        result = sync.build_feed_stock_map(df)
        self.assertEqual(len(result), 505)
        self.assertEqual(result['100000'], 0)
        self.assertEqual(result['100504'], 504)

    def test_missing_local_file_cannot_use_online_in_local_only(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(sync,'FALLBACK_FEED_PATH',str(Path(td)/'missing.csv')), \
                 patch.object(sync,'FEED_SOURCE_MODE','local_only'), \
                 patch.object(sync.requests,'get',side_effect=AssertionError('Online request must not run')):
                with self.assertRaises(FileNotFoundError): sync.download_feed()

    def test_missing_local_file_can_use_online_only_if_explicitly_enabled(self):
        class Response:
            content = csv_text(('105379',7)).encode()
            def raise_for_status(self): pass
        with tempfile.TemporaryDirectory() as td:
            with patch.object(sync,'FALLBACK_FEED_PATH',str(Path(td)/'missing.csv')), \
                 patch.object(sync,'FEED_SOURCE_MODE','local_first'), \
                 patch.object(sync.requests,'get',return_value=Response()) as get:
                df = sync.download_feed()
            get.assert_called_once()
            self.assertEqual(sync.build_feed_stock_map(df)['105379'], 7)

    def test_bad_column_or_stock_fails(self):
        with self.assertRaises(RuntimeError): sync._parse_feed_bytes(b'sku;EAN;name;description;category;qty;weight\n','test')
        for value in ('', 'available', '7.4', '-1', '250 pcs'):
            with self.subTest(value=value):
                df = sync._parse_feed_bytes(csv_text(('148023',value)).encode(),'test')
                with self.assertRaises(RuntimeError): sync.build_feed_stock_map(df)

    def test_conflicting_duplicate_does_not_take_maximum(self):
        df = sync._parse_feed_bytes(csv_text(('148023',250),('148023',0)).encode(),'test')
        with self.assertRaises(RuntimeError): sync.build_feed_stock_map(df)

    def test_real_csv_matches_sku_148023(self):
        file = Path(sync.__file__).parent / 'b2b-de.csv'
        df = sync._parse_feed_bytes(file.read_bytes(), 'repository CSV')
        stocks = sync.build_feed_stock_map(df)
        # The feed is routinely replaced, so compare against the actual file, not a permanently fixed quantity.
        row = df.loc[df.iloc[:,0] == '148023']
        if not row.empty:
            self.assertEqual(stocks['148023'], int(row.iloc[0,6]))
        self.assertEqual(len(stocks),len(set(df.iloc[:,0])))

    def test_shopify_zero_is_sent_as_absolute_quantity(self):
        with patch.object(sync,'DRY_RUN',False), patch.object(sync,'shopify_post') as post:
            sync.set_inventory_level(99,123,0)
        post.assert_called_once_with('/inventory_levels/set.json', {'location_id':99,'inventory_item_id':123,'available':0})

if __name__ == '__main__': unittest.main()
