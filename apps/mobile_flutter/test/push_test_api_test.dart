import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/demo_persistence.dart';
import 'package:mobile_flutter/core/network/surf_repository.dart';

class _Memory extends DemoPersistence {
  String token = 'test-only-account-token';
  @override
  Future<String?> loadAccessToken() async => token;
}

class _Adapter implements HttpClientAdapter {
  _Adapter(this.handler);
  final FutureOr<ResponseBody> Function(RequestOptions) handler;
  final calls = <RequestOptions>[];
  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    calls.add(options);
    return handler(options);
  }

  @override
  void close({bool force = false}) {}
}

ResponseBody _json(Object? value, [int status = 200]) =>
    ResponseBody.fromString(
      jsonEncode(value),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );

void main() {
  test(
    'diagnostic uses one authenticated no-body POST to its opaque registration',
    () async {
      final adapter = _Adapter((_) => _json({'status': 'accepted'}));
      final dio = Dio()..httpClientAdapter = adapter;
      final repository = SurfRepository(dio, _Memory());
      await repository.sendPushTest('push_this_device');
      expect(adapter.calls, hasLength(1));
      final call = adapter.calls.single;
      expect(call.method, 'POST');
      expect(
        call.path,
        '/notifications/push/subscriptions/push_this_device/test',
      );
      expect(call.data, isNull);
      expect(call.receiveTimeout, const Duration(seconds: 30));
      expect(call.queryParameters, isEmpty);
      expect(call.headers['Authorization'], 'Bearer test-only-account-token');
    },
  );

  test('diagnostic rejects invalid IDs before any request', () async {
    final adapter = _Adapter((_) => _json({'status': 'accepted'}));
    final repository = SurfRepository(
      Dio()..httpClientAdapter = adapter,
      _Memory(),
    );
    for (final id in [
      '',
      '../foreign',
      '<script>',
      'id?owner=other',
      'x' * 161,
    ]) {
      await expectLater(repository.sendPushTest(id), throwsFormatException);
    }
    expect(adapter.calls, isEmpty);
  });

  test(
    'ambiguous or rejected test never auto-retries or invents acceptance',
    () async {
      for (final response in [
        _json({'status': 'pending'}),
        _json({'status': 'delivered'}),
        _json({'status': true}),
        _json({}),
        _json(null),
        _json({'detail': 'already attempted'}, 409),
        _json({'detail': 'try later'}, 429),
        _json({'detail': 'unconfirmed'}, 503),
      ]) {
        final adapter = _Adapter((_) => response);
        final repository = SurfRepository(
          Dio()..httpClientAdapter = adapter,
          _Memory(),
        );
        await expectLater(
          repository.sendPushTest('push_this_device'),
          throwsA(anything),
        );
        expect(adapter.calls, hasLength(1));
      }
    },
  );

  test(
    'response after a token change cannot confirm the old account test',
    () async {
      final pending = Completer<ResponseBody>();
      final started = Completer<void>();
      final adapter = _Adapter((_) {
        started.complete();
        return pending.future;
      });
      final memory = _Memory();
      final repository = SurfRepository(
        Dio()..httpClientAdapter = adapter,
        memory,
      );
      final sending = repository.sendPushTest('push_this_device');
      await started.future;
      expect(adapter.calls, hasLength(1));
      memory.token = 'other-test-account';
      pending.complete(_json({'status': 'accepted'}));
      await expectLater(sending, throwsA(anything));
      expect(adapter.calls, hasLength(1));
    },
  );
}
