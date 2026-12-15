import 'package:flutter/material.dart';

import '../db/local_db.dart';
import '../utils/format.dart';

Future<Set<String>?> pickInvoicesToSync(BuildContext context) async {
  final all = await LocalDb.instance.saleInvoices(synced: false);
  final pendingIds = {for (final r in all) r['client_uuid'] as String};
  final rows = [
    for (final r in all)
      if (!((r['is_bonus'] as int? ?? 0) == 1 &&
          pendingIds.contains(r['bonus_for_client_uuid'])))
        r,
  ];
  if (rows.isEmpty) return <String>{};
  if (!context.mounted) return null;
  return showModalBottomSheet<Set<String>>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (_) => _InvoiceSyncPicker(rows: rows),
  );
}

class _InvoiceSyncPicker extends StatefulWidget {
  const _InvoiceSyncPicker({required this.rows});

  final List<Map<String, Object?>> rows;

  @override
  State<_InvoiceSyncPicker> createState() => _InvoiceSyncPickerState();
}

class _InvoiceSyncPickerState extends State<_InvoiceSyncPicker> {
  late final Set<String> _picked = {
    for (final r in widget.rows) r['client_uuid'] as String,
  };

  @override
  Widget build(BuildContext context) {
    final all = _picked.length == widget.rows.length;
    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: MediaQuery.of(context).size.height * 0.85),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
            child: Row(children: [
              const Expanded(
                child: Text('اختر الفواتير التي ستُرفع',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
              ),
              TextButton(
                onPressed: () => setState(() {
                  if (all) {
                    _picked.clear();
                  } else {
                    _picked.addAll([for (final r in widget.rows) r['client_uuid'] as String]);
                  }
                }),
                child: Text(all ? 'إلغاء الكل' : 'تحديد الكل'),
              ),
            ]),
          ),
          const Divider(height: 16),
          Flexible(
            child: ListView(
              shrinkWrap: true,
              children: [
                for (final r in widget.rows)
                  CheckboxListTile(
                    value: _picked.contains(r['client_uuid']),
                    onChanged: (v) => setState(() {
                      final id = r['client_uuid'] as String;
                      v == true ? _picked.add(id) : _picked.remove(id);
                    }),
                    title: Text('${r['customer_name'] ?? ''}',
                        style: const TextStyle(fontWeight: FontWeight.w600)),
                    subtitle: Text([
                      if ((r['is_bonus'] as int? ?? 0) == 1) 'بونص',
                      if ((r['family'] as String?)?.isNotEmpty == true) '${r['family']}',
                      '${r['invoice_date'] ?? ''}',
                      fmtMoney(r['total']),
                    ].join(' · ')),
                    controlAffinity: ListTileControlAffinity.leading,
                  ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(12),
            child: Row(children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: () => Navigator.pop(context, Set<String>.of(_picked)),
                  icon: const Icon(Icons.cloud_upload_outlined),
                  label: Text(_picked.isEmpty
                      ? 'مزامنة بدون فواتير'
                      : 'رفع ${_picked.length} فاتورة'),
                ),
              ),
              const SizedBox(width: 8),
              OutlinedButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('إلغاء'),
              ),
            ]),
          ),
        ],
      ),
    );
  }
}
