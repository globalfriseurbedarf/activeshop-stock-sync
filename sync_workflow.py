"""Report SKU-level sync failures without hiding failed connections or incomplete runs."""
import csv
import html
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

CONFIG = {
    'shopify': ('stock_sync_report.csv', 'Shopify'),
    'plenty': ('plenty_stock_sync_report.csv', 'PlentyONE'),
}
OK = {
    'shopify': {'GUNCELLENDI', 'STOK_AYNI_ATLANDI', 'DRY_RUN_GUNCELLENECEK'},
    'plenty': {'GUNCELLENDI_DOGRULANDI', 'STOK_AYNI', 'DRY_RUN_GUNCELLENECEK'},
}
SKIP = {
    'SHOPIFYDA_SKU_BULUNAMADI': 'SKU bulunamadi',
    'PLENTY_SKU_BULUNAMADI': 'SKU bulunamadi',
    'INVENTORY_ITEM_ID_YOK': 'Inventory item yok',
    'SHOPIFY_STOK_TAKIBI_KAPALI': 'Stok takibi kapali',
}


def analyze(platform, rows, original_exit):
    groups = defaultdict(set)
    healthy = errors = systemic = 0
    for row in rows:
        sku = row.get('sku', '').strip()
        status = row.get('status', '').strip()
        if not sku or not status:
            raise RuntimeError('Stok raporunda SKU veya durum eksik.')
        if status in OK[platform]:
            healthy += 1
            continue
        if status in SKIP:
            groups[SKIP[status]].add(sku)
            continue
        errors += 1
        if platform == 'shopify':
            # The current Shopify script stores requests.HTTPError text in status.
            # Only record-level HTTP failures are eligible for a warning.
            match = re.match(r'^HATA:\s*(\d{3})\s+(?:Client|Server) Error:', status)
            isolated = bool(match and int(match.group(1)) in {400, 404, 409, 422, 500, 502, 503, 504})
            label = 'Stok API hatasi' + (f' (HTTP {match.group(1)})' if match else '')
        else:
            isolated = status in {'HATA_LOKASYON', 'HATA_YINELENEN_VARIANT_NUMARASI'}
            if status == 'HATA_STOK_DOGRULAMA' and str(row.get('verified_qty', '')).strip():
                isolated = True
            label = {
                'HATA_LOKASYON': 'Raf veya parti uyusmazligi',
                'HATA_YINELENEN_VARIANT_NUMARASI': 'Mükerrer varyant numarasi',
                'HATA_STOK_DOGRULAMA': 'Stok dogrulanamadi',
                'HATA_API': 'Stok API hatasi',
                'HATA_GONDERILMEDI': 'Gonderilemedi',
            }.get(status, 'Tamamlanmamis veya bilinmeyen durum')
        if not isolated:
            systemic += 1
        groups[label].add(sku)
    # Do not hide a failed authentication, aborted batch, missing verification,
    # unrecognized exit code, no healthy records, or widespread record errors.
    fatal = (not rows or not healthy or systemic > 0 or errors >= healthy
             or original_exit not in (0, 1) or (original_exit == 1 and errors == 0))
    return groups, fatal


def write_summary(platform, groups, fatal):
    title = CONFIG[platform][1]
    lines = [f'## {title} - Guncellenemeyen SKU\'lar', '']
    if not groups:
        lines.append('Guncellenemeyen SKU yok.')
    else:
        for label, skus in sorted(groups.items()):
            lines.extend([f'**{label} ({len(skus)})**', '',
                          ', '.join('<code>' + html.escape(sku.replace('\n', ' ').replace('\r', ' ')) + '</code>'
                                    for sku in sorted(skus)), ''])
    if fatal:
        lines.extend(['', '**Sistem hatasi veya tamamlanmamis islem. GitHub kaydi basarisiz kalir.**'])
    summary = os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as file:
            file.write('\n'.join(lines) + '\n\n')
    if groups and not fatal:
        print(f'::warning::{title}: Guncellenemeyen SKU listesi Summary bolumunde.', flush=True)


def main(platform):
    if platform not in CONFIG:
        raise ValueError('Platform shopify veya plenty olmali.')
    report = Path(CONFIG[platform][0])
    # Never accept a report left over from an older run.
    report.unlink(missing_ok=True)
    if platform == 'shopify':
        from stock_sync import main as sync_main
    else:
        from plenty_sync import main as sync_main
    try:
        exit_code = sync_main()
    except SystemExit as exc:
        # The Shopify script explicitly exits after writing its final report.
        exit_code = exc.code
    exit_code = 0 if exit_code is None else exit_code
    # Unexpected exceptions propagate; an early failure cannot be normalized.
    if not report.is_file():
        raise RuntimeError(f'{platform}: Yeni stok raporu olusturulamadi.')
    with report.open(encoding='utf-8-sig', newline='') as file:
        rows = list(csv.DictReader(file))
    groups, fatal = analyze(platform, rows, exit_code)
    write_summary(platform, groups, fatal)
    return 1 if fatal else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
