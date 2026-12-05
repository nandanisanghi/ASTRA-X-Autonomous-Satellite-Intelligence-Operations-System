import 'package:flutter/material.dart';

import 'api.dart';

void main() => runApp(const AstraApp());

const statusColor = {
  'nominal': Color(0xFF22C55E),
  'warning': Color(0xFFF59E0B),
  'critical': Color(0xFFEF4444),
};

class AstraApp extends StatelessWidget {
  const AstraApp({super.key});

  @override
  Widget build(BuildContext context) => MaterialApp(
        title: 'ASTRA-X Mission Control',
        debugShowCheckedModeBanner: false,
        theme: ThemeData(
          colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xFF38BDF8), brightness: Brightness.dark),
          scaffoldBackgroundColor: const Color(0xFF070B14),
          useMaterial3: true,
        ),
        home: const ConnectScreen(),
      );
}

// ---------------------------------------------------------------- connect
class ConnectScreen extends StatefulWidget {
  const ConnectScreen({super.key});
  @override
  State<ConnectScreen> createState() => _ConnectScreenState();
}

class _ConnectScreenState extends State<ConnectScreen> {
  final _url = TextEditingController(text: 'http://10.0.2.2:8000');

  @override
  Widget build(BuildContext context) => Scaffold(
        body: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 420),
            child: Padding(
              padding: const EdgeInsets.all(24),
              child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                const Text('ASTRA-X', style: TextStyle(fontSize: 34, fontWeight: FontWeight.w800, letterSpacing: 3)),
                const Text('AI satellite operations · mission control', style: TextStyle(color: Colors.white54)),
                const SizedBox(height: 28),
                TextField(controller: _url, decoration: const InputDecoration(labelText: 'Ground backend URL', border: OutlineInputBorder())),
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: () {
                    final api = AstraApi(_url.text.trim())..connect();
                    Navigator.of(context).pushReplacement(MaterialPageRoute(builder: (_) => Dashboard(api: api)));
                  },
                  child: const Text('Connect'),
                ),
              ]),
            ),
          ),
        ),
      );
}

// -------------------------------------------------------------- dashboard
class Dashboard extends StatefulWidget {
  const Dashboard({super.key, required this.api});
  final AstraApi api;
  @override
  State<Dashboard> createState() => _DashboardState();
}

class _DashboardState extends State<Dashboard> {
  int _tab = 0;

  @override
  void dispose() {
    widget.api.dispose();
    super.dispose();
  }

  Future<void> _do(Future<void> Function() f, String ok) async {
    final m = ScaffoldMessenger.of(context);
    try {
      await f();
      m.showSnackBar(SnackBar(content: Text(ok)));
    } catch (e) {
      m.showSnackBar(SnackBar(content: Text('Failed: $e'), backgroundColor: Colors.red.shade900));
    }
  }

  @override
  Widget build(BuildContext context) => StreamBuilder<Map<String, dynamic>>(
        stream: widget.api.states,
        builder: (context, snap) {
          if (snap.hasError) {
            return Scaffold(body: Center(child: Text('Connection lost: ${snap.error}')));
          }
          final s = snap.data;
          if (s == null || s['type'] == 'status') {
            return Scaffold(
              body: Center(
                child: Column(mainAxisSize: MainAxisSize.min, children: [
                  const CircularProgressIndicator(),
                  const SizedBox(height: 16),
                  Text(s?['message']?.toString() ?? 'Connecting…'),
                ]),
              ),
            );
          }
          final ai = (s['ai'] as Map).cast<String, dynamic>();
          final pending = (s['decisions'] as List).where((d) => d['status'] == 'pending').length;
          final pages = [_overview(s, ai), _decisions(s), _control(s)];
          return Scaffold(
            appBar: AppBar(
              title: const Text('ASTRA-X'),
              actions: [
                Padding(
                  padding: const EdgeInsets.only(right: 12),
                  child: Chip(
                    label: Text(ai['status'].toString().toUpperCase()),
                    backgroundColor: statusColor[ai['status']]!.withOpacity(.25),
                  ),
                ),
              ],
            ),
            body: pages[_tab],
            bottomNavigationBar: NavigationBar(
              selectedIndex: _tab,
              onDestinationSelected: (i) => setState(() => _tab = i),
              destinations: [
                const NavigationDestination(icon: Icon(Icons.satellite_alt), label: 'Health'),
                NavigationDestination(
                    icon: Badge(isLabelVisible: pending > 0, label: Text('$pending'), child: const Icon(Icons.gavel)),
                    label: 'Decisions'),
                const NavigationDestination(icon: Icon(Icons.tune), label: 'Control'),
              ],
            ),
          );
        },
      );

  // ---- health
  Widget _overview(Map<String, dynamic> s, Map<String, dynamic> ai) {
    final subs = (ai['subsystems'] as Map).cast<String, dynamic>();
    final diags = (ai['diagnoses'] as List?) ?? [];
    final tel = (s['telemetry'] as Map).cast<String, dynamic>();
    final comms = (s['comms'] as Map?)?.cast<String, dynamic>() ?? {};
    return ListView(padding: const EdgeInsets.all(12), children: [
      Row(children: [
        _metric('Health', '${ai['health']}', '%'),
        _metric('Anomaly', '${ai['anomaly_score']}', ''),
        _metric('SOC', (tel['soc'] as num).toStringAsFixed(1), '%'),
      ]),
      Row(children: [
        _metric('Payload', (tel['temp_payload'] as num).toStringAsFixed(1), '°C'),
        _metric('C/N0', (tel['cn0'] as num).toStringAsFixed(1), 'dBHz'),
        _metric('Link', tel['link_visible'] == true ? '${comms['modcod'] ?? '-'}' : 'LOS', ''),
      ]),
      const SizedBox(height: 8),
      _section('Subsystem risk'),
      ...subs.entries.map((e) {
        final v = (e.value as Map).cast<String, dynamic>();
        final c = statusColor[v['status']]!;
        return ListTile(
          dense: true,
          title: Text(v['label'].toString()),
          subtitle: LinearProgressIndicator(value: (v['risk'] as num) / 100, color: c, backgroundColor: Colors.white10),
          trailing: Text('${(v['risk'] as num).round()}', style: TextStyle(color: c, fontWeight: FontWeight.bold)),
        );
      }),
      _section(diags.length > 1 ? '${diags.length} concurrent root causes' : 'AI diagnosis'),
      if (diags.isEmpty) const ListTile(title: Text('No fault diagnosed'), leading: Icon(Icons.check_circle, color: Color(0xFF22C55E))),
      ...diags.map((d) => Card(
            child: ListTile(
              leading: const Icon(Icons.report_problem, color: Color(0xFFF59E0B)),
              title: Text(d['label'].toString()),
              subtitle: Text('${d['subsystem']} · ${d['source']} ${((d['probability'] as num) * 100).round()} %'
                  ' · severity ${(d['severity_est'] as num).toStringAsFixed(2)}'),
            ),
          )),
      if (ai['issue'] != null) Padding(padding: const EdgeInsets.all(8), child: Text(ai['issue'].toString(), style: const TextStyle(color: Colors.white70))),
    ]);
  }

  // ---- decisions (human in the loop)
  Widget _decisions(Map<String, dynamic> s) {
    final ds = (s['decisions'] as List).cast<Map>();
    if (ds.isEmpty) return const Center(child: Text('No decisions yet'));
    return ListView(
      padding: const EdgeInsets.all(12),
      children: ds.map((d) {
        final cands = (d['candidates'] as List).cast<Map>();
        final pending = d['status'] == 'pending';
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Expanded(child: Text('#${d['id']}  ${d['issue']}', style: const TextStyle(fontWeight: FontWeight.bold))),
                Chip(label: Text(d['status'].toString())),
              ]),
              if ((d['concurrent'] as List?)?.isNotEmpty ?? false)
                Text('Concurrent: ${(d['concurrent'] as List).join(', ')}', style: const TextStyle(color: Colors.white60)),
              const SizedBox(height: 6),
              ...cands.take(4).map((c) => ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    leading: Icon(c['action'] == d['recommended'] ? Icons.star : Icons.circle_outlined,
                        color: c['action'] == d['recommended'] ? const Color(0xFF38BDF8) : Colors.white38),
                    title: Text(c['description'].toString()),
                    subtitle: Text('score ${c['score']} · safety ${c['safety_score']} · '
                        '${(c['violations'] as List).length} predicted violations${c['critical'] == true ? ' · CRITICAL' : ''}'),
                    trailing: pending
                        ? TextButton(
                            onPressed: () => _confirm(d['id'] as int, c['action'].toString(), c['description'].toString(), c['critical'] == true),
                            child: const Text('Approve'))
                        : null,
                  )),
              if (pending)
                Align(
                  alignment: Alignment.centerRight,
                  child: OutlinedButton(onPressed: () => _do(() => widget.api.reject(d['id'] as int), 'Decision rejected'), child: const Text('Reject')),
                ),
              if (d['outcome'] != null) Text('Outcome: ${(d['outcome'] as Map)['result']}', style: const TextStyle(color: Colors.white70)),
            ]),
          ),
        );
      }).toList(),
    );
  }

  Future<void> _confirm(int id, String action, String desc, bool critical) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (_) => AlertDialog(
        title: Text(critical ? 'Approve CRITICAL command?' : 'Approve command?'),
        content: Text('$desc\n\nThe command is sent to the spacecraft and its outcome is verified automatically.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Approve')),
        ],
      ),
    );
    if (ok == true) await _do(() => widget.api.approve(id, action), 'Command approved');
  }

  // ---- control
  Widget _control(Map<String, dynamic> s) {
    final faults = (widget.api.meta['faults'] as Map?)?.cast<String, dynamic>() ?? {};
    final scen = (widget.api.meta['scenarios'] as Map?)?.cast<String, dynamic>() ?? {};
    final calib = ((s['ai'] as Map)['calibration'] as Map?)?.cast<String, dynamic>() ?? {};
    final mismatch = ((s['plant_params'] as Map?) ?? {}).isNotEmpty;
    return ListView(padding: const EdgeInsets.all(12), children: [
      _section('Autonomy'),
      SegmentedButton<String>(
        segments: const [ButtonSegment(value: 'advisory', label: Text('Advisory')), ButtonSegment(value: 'semi', label: Text('Semi-autonomous'))],
        selected: {s['autonomy'].toString()},
        onSelectionChanged: (v) => _do(() => widget.api.control({'autonomy': v.first}), 'Autonomy: ${v.first}'),
      ),
      _section('Scenarios (simulation)'),
      Wrap(spacing: 8, runSpacing: 8, children: scen.entries.map((e) => ActionChip(
            label: Text(e.value.toString()),
            onPressed: () => _do(() => widget.api.scenario(e.key), 'Scenario started'))).toList()),
      _section('Inject fault (simulator ground truth)'),
      Wrap(spacing: 8, runSpacing: 8, children: [
        ...faults.entries.map((e) => ActionChip(
            avatar: const Icon(Icons.bolt, size: 16),
            label: Text(e.key),
            onPressed: () => _do(() => widget.api.inject(e.key), 'Injected ${e.key}'))),
        ActionChip(label: const Text('Clear all'), onPressed: () => _do(widget.api.clearFaults, 'Faults cleared')),
      ]),
      _section('Digital-twin calibration'),
      SwitchListTile(
        title: const Text('Spacecraft differs from model'),
        subtitle: Text(calib['commissioning'] == true
            ? 'Commissioning · ${calib['remaining_s']} s left'
            : 'Calibrated · ${calib['updates'] ?? 0} updates'),
        value: mismatch,
        onChanged: (v) => _do(() => widget.api.plant(v ? 'mismatch' : 'matched'), v ? 'Model mismatch applied' : 'Model matched'),
      ),
      OutlinedButton.icon(icon: const Icon(Icons.refresh), label: const Text('Recalibrate twin'),
          onPressed: () => _do(widget.api.recalibrate, 'Calibration restarted')),
    ]);
  }

  Widget _metric(String k, String v, String unit) => Expanded(
        child: Card(
          child: Padding(
            padding: const EdgeInsets.all(10),
            child: Column(children: [
              Text(k, style: const TextStyle(color: Colors.white54, fontSize: 12)),
              Text('$v$unit', style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold)),
            ]),
          ),
        ),
      );

  Widget _section(String t) => Padding(
        padding: const EdgeInsets.fromLTRB(4, 16, 4, 6),
        child: Text(t.toUpperCase(), style: const TextStyle(color: Color(0xFF38BDF8), fontSize: 12, letterSpacing: 1.2, fontWeight: FontWeight.w700)),
      );
}
