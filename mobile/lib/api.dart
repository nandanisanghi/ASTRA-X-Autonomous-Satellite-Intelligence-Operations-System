import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

/// Thin client for the ASTRA-X backend (same API as the web dashboard).
class AstraApi {
  AstraApi(String base) : base = base.replaceAll(RegExp(r'/+$'), '');

  final String base;
  WebSocketChannel? _ch;
  Timer? _ping;
  final _states = StreamController<Map<String, dynamic>>.broadcast();
  Map<String, dynamic> meta = {};

  /// Live `state` snapshots (2 Hz) and `status` messages while models load.
  Stream<Map<String, dynamic>> get states => _states.stream;

  void connect() {
    final ws = Uri.parse(base).replace(scheme: base.startsWith('https') ? 'wss' : 'ws', path: '/ws');
    _ch = WebSocketChannel.connect(ws);
    _ch!.stream.listen((raw) {
      final msg = jsonDecode(raw as String) as Map<String, dynamic>;
      if (msg['type'] == 'backlog') {
        meta = (msg['meta'] as Map?)?.cast<String, dynamic>() ?? {};
      } else {
        _states.add(msg);
      }
    }, onError: (e) => _states.addError(e), onDone: () => _states.addError('connection closed'));
    _ping = Timer.periodic(const Duration(seconds: 20), (_) => _ch?.sink.add('ping'));
  }

  Future<Map<String, dynamic>> post(String path, [Map<String, dynamic>? body]) async {
    final r = await http.post(Uri.parse('$base$path'),
        headers: {'Content-Type': 'application/json'}, body: jsonEncode(body ?? {}));
    final out = r.body.isEmpty ? <String, dynamic>{} : jsonDecode(r.body) as Map<String, dynamic>;
    if (r.statusCode >= 400) throw Exception(out['detail'] ?? 'HTTP ${r.statusCode}');
    return out;
  }

  Future<void> approve(int id, String action) => post('/api/decision/$id/approve', {'action': action, 'operator': 'mobile'});
  Future<void> reject(int id) => post('/api/decision/$id/reject');
  Future<void> inject(String fault, {double severity = 1.0, double ramp = 90}) =>
      post('/api/fault', {'name': fault, 'severity': severity, 'ramp': ramp});
  Future<void> clearFaults() => post('/api/clear');
  Future<void> scenario(String name) => post('/api/scenario/$name');
  Future<void> plant(String preset) => post('/api/plant', {'preset': preset});
  Future<void> recalibrate() => post('/api/recalibrate');
  Future<void> control(Map<String, dynamic> body) => post('/api/control', body);

  void dispose() {
    _ping?.cancel();
    _ch?.sink.close();
    _states.close();
  }
}
