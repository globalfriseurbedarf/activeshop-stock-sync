"""ActiveShop A=sku, G=qty -> PlentyONE physical stock (Active Shop warehouse ID 2 only).
REST schema: https://github.com/plentymarkets/api-doc/blob/master/plentymarkets/openApiV2/openApiV2WithExamples.json
No API secrets are stored in this repository.
"""
import csv
import os
import sys
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests

from stock_sync import build_feed_stock_map, clean_sku, download_feed, log


ACTIVE_SHOP_WAREHOUSE_ID = 2
ACTIVE_SHOP_WAREHOUSE_NAME = 'Active Shop'

REPORT = 'plenty_stock_sync_report.csv'
FIELDS = ['sku', 'variation_id', 'warehouse_id', 'storage_location_id', 'old_qty',
          'csv_qty', 'verified_qty', 'status', 'detail']


def config_int(name, optional=False):
    raw = os.getenv(name, '').strip()
    if optional and not raw:
        return None
    if not raw.isdigit() or (int(raw) == 0 and not optional):
        raise RuntimeError(f'{name} gecerli bir ID olmali.')
    return int(raw)


def active_shop_warehouse():
    """No configuration may redirect this supplier's stock to a different warehouse."""
    raw = os.getenv('PLENTY_WAREHOUSE_ID', '').strip()
    if raw and raw != str(ACTIVE_SHOP_WAREHOUSE_ID):
        raise RuntimeError('Sadece Active Shop (Lager-ID 2) kullanilabilir. Yanlis depo ayari; stok yazilmadi.')
    return ACTIVE_SHOP_WAREHOUSE_ID


class PlentyClient:
    def __init__(self, base_url, username, password):
        url = base_url.strip().rstrip('/')
        if url.endswith('/rest'):
            url = url[:-5]
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.path or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise RuntimeError('PLENTY_BASE_URL HTTPS sistem adresi olmali (ornegin https://pXXXXX.plentymarkets-cloud-de.com).')
        if not username or not password:
            raise RuntimeError('PLENTY_USERNAME ve PLENTY_PASSWORD gerekli.')
        self.base = url
        self.username = username
        self.password = password
        self.session = requests.Session()
        self.session.headers.update({'Accept': 'application/json'})

    def login(self):
        self.session.headers.pop('Authorization', None)
        response = self.session.post(self.base + '/rest/login', json={
            'username': self.username, 'password': self.password}, timeout=(15, 60), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f'PlentyONE giris basarisiz: HTTP {response.status_code}')
        data = response.json()
        token = data.get('accessToken') or data.get('access_token')
        if not token:
            raise RuntimeError('PlentyONE erisim tokeni bulunamadi.')
        self.session.headers['Authorization'] = 'Bearer ' + token

    def request(self, method, path, **kwargs):
        if 'Authorization' not in self.session.headers:
            self.login()
        refreshed = False
        for attempt in range(6):
            response = self.session.request(method, self.base + path, timeout=(15, 90),
                                            allow_redirects=False, **kwargs)
            if response.status_code == 401 and not refreshed:
                self.login()
                refreshed = True
                continue
            if response.status_code == 429 and attempt < 5:
                try:
                    delay = float(response.headers.get('Retry-After', 10))
                except ValueError:
                    delay = 10
                log(f'PlentyONE rate limit: {max(1, delay):.0f} saniye bekleniyor')
                time.sleep(max(1, min(delay, 120)))
                continue
            if not 200 <= response.status_code < 300:
                # Do not blindly replay a PUT after ambiguous server/network errors.
                raise RuntimeError(f'PlentyONE {method} {path}: HTTP {response.status_code}; {response.text[:400]}')
            if method == 'GET':
                return response.json()
            return None
        raise RuntimeError(f'PlentyONE istek siniri asildi: {path}')

    def pages(self, path, params=None):
        page = 1
        while True:
            data = self.request('GET', path, params={**(params or {}), 'page': page, 'itemsPerPage': 250})
            if not isinstance(data, dict) or not isinstance(data.get('entries'), list):
                raise RuntimeError(f'PlentyONE sayfa bicimi hatali: {path}')
            if int(data.get('page', page)) != page:
                raise RuntimeError(f'PlentyONE sayfa numarasi hatali: {path}')
            yield from data['entries']
            last = data.get('isLastPage')
            if last is True or last == 1 or str(last).lower() == 'true':
                break
            if last is None and data.get('lastPageNumber') is not None:
                if page >= int(data['lastPageNumber']):
                    break
            elif last is None:
                raise RuntimeError(f'PlentyONE sayfalama bilgisi eksik: {path}')
            if not data['entries']:
                raise RuntimeError(f'PlentyONE bos ara sayfa: {path}')
            page += 1


def quantity(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise RuntimeError(f'PlentyONE stok degeri okunamadi: {value!r}')
    if not result.is_finite():
        raise RuntimeError(f'PlentyONE stok degeri gecersiz: {value!r}')
    return result


def warehouse_stock(client, warehouse):
    result = {}
    for row in client.pages(f'/rest/stockmanagement/warehouses/{warehouse}/stock'):
        if int(row['warehouseId']) != warehouse:
            raise RuntimeError('PlentyONE stok cevabinda farkli depo bulundu.')
        variation_id = int(row['variationId'])
        if variation_id in result:
            raise RuntimeError(f'PlentyONE stok listesinde tekrar eden varyant: {variation_id}')
        result[variation_id] = quantity(row['stockPhysical'])
    return result


def stock_locations(client, warehouse, variation_ids):
    result = defaultdict(list)
    if not variation_ids:
        return result
    for row in client.pages(f'/rest/stockmanagement/warehouses/{warehouse}/stock/storageLocations'):
        if int(row['warehouseId']) != warehouse:
            raise RuntimeError('PlentyONE lokasyon cevabinda farkli depo bulundu.')
        variation_id = int(row['variationId'])
        if variation_id in variation_ids:
            result[variation_id].append(row)
    return result


def build_correction(variation_id, warehouse, target, old, locations, configured_location=None):
    """Single supplier storage location; never redistribute or clear a different bin blindly."""
    nonzero = [r for r in locations if quantity(r['quantity']) != 0]
    if sum((quantity(r['quantity']) for r in nonzero), Decimal(0)) != old:
        raise RuntimeError('Depo toplam stogu ile raf stoklari uyusmuyor; guvenlik nedeniyle yazilmadi.')
    if len(nonzero) > 1:
        raise RuntimeError('Birden fazla dolu raf/parti var; otomatik depo toplam duzeltmesi guvenli degil.')
    if nonzero:
        row = nonzero[0]
        if row.get('batch') or str(row.get('bestBeforeDate') or '') not in ('', '0000-00-00'):
            raise RuntimeError('Parti/SKT takibi olan stok otomatik degistirilmedi.')
        location = int(row['storageLocationId'])
        if configured_location is not None and location != configured_location:
            raise RuntimeError('Mevcut stok ayarlanan raf disinda; otomatik tasima yapilmadi.')
    else:
        location = configured_location
    payload = {'variationId': variation_id, 'warehouseId': warehouse, 'quantity': target, 'reasonId': 301}
    if location is not None:
        payload['storageLocationId'] = location
    return payload


def write_report(rows, path=REPORT):
    with open(path, 'w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def synchronize(client, feed, warehouse, storage_location=None, dry_run=False, batch_size=50, report_path=REPORT):
    if warehouse != ACTIVE_SHOP_WAREHOUSE_ID:
        raise RuntimeError('Sadece Active Shop (Lager-ID 2) kullanilabilir; stok yazilmadi.')
    if not feed or any(type(qty) is not int or qty < 0 for qty in feed.values()):
        raise RuntimeError('G sutunu stok haritasi gecersiz.')
    if not 1 <= batch_size <= 100:
        raise RuntimeError('PLENTY_BATCH_SIZE 1-100 arasinda olmali.')
    depot = client.request('GET', f'/rest/stockmanagement/warehouses/{warehouse}')
    if not isinstance(depot, dict) or int(depot.get('id', -1)) != warehouse:
        raise RuntimeError('PlentyONE hedef depo dogrulanamadi.')
    depot_name = str(depot.get('name') or '').strip()
    if depot_name and ''.join(depot_name.casefold().split()) != ''.join(ACTIVE_SHOP_WAREHOUSE_NAME.casefold().split()):
        raise RuntimeError('Lager-ID 2 depo adi Active Shop ile eslesmiyor; stok yazilmadi.')
    log(f'PlentyONE hedef depo: {warehouse} | {depot.get("name", "")} | DRY_RUN={dry_run}')
    if storage_location is not None and storage_location != 0:
        # Location 0 is Plenty's standard storage location; other IDs must be in this warehouse.
        locations = client.request('GET', f'/rest/stockmanagement/warehouses/{warehouse}/management/storageLocations/{storage_location}')
        if not isinstance(locations, dict) or int(locations.get('id', -1)) != storage_location:
            raise RuntimeError('PlentyONE hedef raf dogrulanamadi.')
    # Every page, no stock > 0 / active / 250-SKU filter. Number is the variation number, not item ID.
    matches = defaultdict(set)
    for row in client.pages('/rest/items/variations'):
        sku = clean_sku(row.get('number'))
        if sku in feed:
            matches[sku].add(int(row['id']))
    current = warehouse_stock(client, warehouse)
    changed_ids = {next(iter(ids)) for sku, ids in matches.items() if len(ids) == 1 and current.get(next(iter(ids)), Decimal(0)) != feed[sku]}
    locations = stock_locations(client, warehouse, changed_ids)
    rows = []
    pending = []
    for sku, target in feed.items():
        row = {'sku': sku, 'variation_id': '', 'warehouse_id': warehouse,
               'storage_location_id': '', 'old_qty': '', 'csv_qty': target,
               'verified_qty': '', 'status': '', 'detail': ''}
        rows.append(row)
        ids = matches.get(sku, set())
        if not ids:
            row['status'] = 'PLENTY_SKU_BULUNAMADI'
            continue
        if len(ids) != 1:
            row.update(status='HATA_YINELENEN_VARIANT_NUMARASI', detail=','.join(str(i) for i in sorted(ids)))
            continue
        vid = next(iter(ids))
        old = current.get(vid, Decimal(0))
        row.update(variation_id=vid, old_qty=str(old))
        if old == target:
            row.update(status='STOK_AYNI', verified_qty=str(old))
            continue
        try:
            payload = build_correction(vid, warehouse, target, old, locations.get(vid, []), storage_location)
        except RuntimeError as exc:
            row.update(status='HATA_LOKASYON', detail=str(exc))
            continue
        row.update(storage_location_id=payload.get('storageLocationId', ''),
                   status='DRY_RUN_GUNCELLENECEK' if dry_run else 'BEKLIYOR')
        pending.append((payload, row))
    if not matches:
        write_report(rows, report_path)
        raise RuntimeError('PlentyONE ve CSV arasinda hic SKU eslesmedi. Stok yazilmadi.')
    write_report(rows, report_path)
    if not dry_run:
        # Zero targets first. No stock increment: quantity is the final absolute physical quantity.
        pending.sort(key=lambda pair: pair[0]['quantity'] != 0)
        for start in range(0, len(pending), batch_size):
            batch = pending[start:start + batch_size]
            try:
                client.request('PUT', f'/rest/stockmanagement/warehouses/{warehouse}/stock/correction',
                               json={'corrections': [p for p, _ in batch]})
                for _, row in batch:
                    row['status'] = 'GONDERILDI_DOGRULANACAK'
                log(f'PlentyONE stok paketi: {min(start + batch_size, len(pending))}/{len(pending)}')
            except Exception as exc:
                for _, row in batch:
                    row.update(status='HATA_API', detail=str(exc))
                # A systemic error (auth, payload or permissions) should not hammer the server.
                for _, row in pending[start + len(batch):]:
                    row.update(status='HATA_GONDERILMEDI', detail='Onceki stok paketi hatasi nedeniyle durduruldu.')
                break
            finally:
                write_report(rows, report_path)
        if pending:
            # Read back actual physical stock; do not label an HTTP 200 as success by itself.
            to_verify = [(p, r) for p, r in pending if r['status'] in ('GONDERILDI_DOGRULANACAK', 'HATA_API')]
            try:
                for attempt in range(3):
                    verified = warehouse_stock(client, warehouse)
                    if all(verified.get(p['variationId'], Decimal(0)) == p['quantity'] for p, _ in to_verify):
                        break
                    if attempt < 2:
                        time.sleep(5)
                for p, row in to_verify:
                    actual = verified.get(p['variationId'], Decimal(0))
                    row['verified_qty'] = str(actual)
                    if actual == p['quantity']:
                        row['status'] = 'GUNCELLENDI_DOGRULANDI'
                    else:
                        row['status'] = 'HATA_STOK_DOGRULAMA'
                        row['detail'] = (row['detail'] + f' | Beklenen: {p["quantity"]}, okunan: {actual}').strip(' |')
            except Exception as exc:
                for _, row in to_verify:
                    row.update(status='HATA_STOK_DOGRULAMA', detail=str(exc))
    write_report(rows, report_path)
    counts = defaultdict(int)
    for row in rows:
        counts[row['status']] += 1
    log(f'PlentyONE stok ozeti: {dict(counts)} | Rapor: {report_path}')
    return rows


def main():
    feed = build_feed_stock_map(download_feed())
    only_sku = os.getenv('SYNC_ONLY_SKU', '').strip()
    if only_sku:
        if only_sku not in feed:
            raise RuntimeError(f'Test SKU CSV dosyasinda bulunamadi: {only_sku}')
        feed = {only_sku: feed[only_sku]}
    warehouse = active_shop_warehouse()
    location = config_int('PLENTY_STORAGE_LOCATION_ID', optional=True)
    client = PlentyClient(os.getenv('PLENTY_BASE_URL', ''), os.getenv('PLENTY_USERNAME', ''), os.getenv('PLENTY_PASSWORD', ''))
    dry_run = os.getenv('DRY_RUN', 'true').strip().lower() != 'false'
    rows = synchronize(client, feed, warehouse, location, dry_run,
                       int(os.getenv('PLENTY_BATCH_SIZE', '50')))
    return int(any(r['status'].startswith('HATA') for r in rows))


if __name__ == '__main__':
    sys.exit(main())
