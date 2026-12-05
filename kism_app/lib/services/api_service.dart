import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:file_picker/file_picker.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import '../config/api_config.dart';

class ApiException implements Exception {
  final String message;
  final int? statusCode;

  ApiException(this.message, {this.statusCode});

  @override
  String toString() => message;
}

class KismApiService {
  static const _tokenKey = 'kism_auth_token';
  static const _serverKey = 'kism_server_url';

  String baseUrl = ApiConfig.baseUrl;
  String? token;

  /// v3.1 — Firebase ID-token provider for the FILE PIPE only
  /// ([uploadFile], [downloadFile], [getFiles]).
  /// The owning screen/service sets it from the current Firebase session.
  /// Bot file-pipe calls prefer this token; the central FastAPI methods
  /// require it and never fall back to a Telegram token.
  Future<String?> Function()? firebaseTokenProvider;

  void setFirebaseTokenProvider(Future<String?> Function()? provider) {
    firebaseTokenProvider = provider;
  }

  /// Builds the `Authorization` header for a file-pipe call.
  /// Firebase ID token wins when the provider returns one; otherwise
  /// the Telegram session token; an empty map when neither exists.
  /// A provider error also falls back to the Telegram token.
  /// Public so tests can verify the selection without network.
  Future<Map<String, String>> buildFileHeaders() async {
    String? firebaseToken;
    try {
      firebaseToken = await firebaseTokenProvider?.call();
    } catch (_) {
      firebaseToken = null;
    }
    final effective = (firebaseToken != null && firebaseToken.isNotEmpty)
        ? firebaseToken
        : token;
    if (effective == null || effective.isEmpty) return {};
    return {'Authorization': 'Bearer $effective'};
  }

  Uri _centralUri(String path, {Map<String, String>? queryParameters}) {
    final base = ApiConfig.centralApiBaseUrl
        .trim()
        .replaceAll(RegExp(r'/+$'), '');
    final parsed = Uri.tryParse(base);
    if (parsed == null ||
        !parsed.hasScheme ||
        parsed.host.isEmpty ||
        parsed.host.toLowerCase().startsWith('your-')) {
      throw ApiException(
        'لم يتم ضبط عنوان KISM Central API في إعدادات البناء.',
      );
    }
    return parsed.replace(
      path: path.startsWith('/') ? path : '/$path',
      queryParameters: queryParameters,
    );
  }

  /// Creates a short-lived, single-use Telegram account-link challenge.
  /// It is authenticated with a Firebase ID token, never a Telegram session token.
  Future<Map<String, dynamic>> createTelegramLinkChallenge() async {
    String? firebaseToken;
    try {
      firebaseToken = await firebaseTokenProvider?.call();
    } catch (_) {
      firebaseToken = null;
    }
    if (firebaseToken == null || firebaseToken.isEmpty) {
      throw ApiException(
        'سجّل الدخول بحساب Firebase أولاً لربط Telegram.',
      );
    }
    final res = await _run(
      () => http.post(
        _centralUri('/v1/link/telegram/challenge'),
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'Authorization': 'Bearer $firebaseToken',
        },
        body: '{}',
      ),
    );
    final data = await _decode(res, clearOnUnauthorized: false);
    final code = data['code']?.toString() ?? '';
    if (code.isEmpty) {
      throw ApiException('لم يتم إنشاء رمز الربط.');
    }
    return data;
  }

  /// Verifies the saved Telegram login token against Neon and links it to
  /// the current Firebase session. The Telegram ID is never client-supplied.
  Future<Map<String, dynamic>> linkTelegramSession() async {
    final telegramToken = token;
    if (telegramToken == null || telegramToken.isEmpty) {
      throw ApiException('انتهت جلسة Telegram. سجّل الدخول مجدداً.');
    }
    String? firebaseToken;
    try {
      firebaseToken = await firebaseTokenProvider?.call();
    } catch (_) {
      firebaseToken = null;
    }
    if (firebaseToken == null || firebaseToken.isEmpty) {
      throw ApiException('تعذّر التحقق من جلسة Firebase.');
    }
    final res = await _run(
      () => http.post(
        _centralUri('/v1/link/telegram/session'),
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'Authorization': 'Bearer $firebaseToken',
        },
        body: jsonEncode({'telegram_session_token': telegramToken}),
      ),
    );
    return _decode(res, clearOnUnauthorized: false);
  }

  Future<http.Response> _centralCall(
    String method,
    String path, {
    Map<String, dynamic>? body,
    Map<String, String>? queryParameters,
  }) async {
    String? firebaseToken;
    try {
      firebaseToken = await firebaseTokenProvider?.call();
    } catch (_) {
      firebaseToken = null;
    }
    if (firebaseToken == null || firebaseToken.isEmpty) {
      throw ApiException('يجب تسجيل الدخول بحساب Firebase أولاً.');
    }
    final headers = {
      'Accept': 'application/json',
      'Authorization': 'Bearer $firebaseToken',
      if (body != null) 'Content-Type': 'application/json',
    };
    final uri = _centralUri(path, queryParameters: queryParameters);
    final response = switch (method) {
      'GET' => await _run(() => http.get(uri, headers: headers)),
      'POST' => await _run(
          () => http.post(uri, headers: headers, body: jsonEncode(body ?? {})),
        ),
      'PATCH' => await _run(
          () => http.patch(uri, headers: headers, body: jsonEncode(body ?? {})),
        ),
      _ => throw ArgumentError.value(method, 'method', 'Unsupported HTTP method'),
    };
    return response;
  }

  Future<Map<String, dynamic>> getCentralMe() async => _decode(
        await _centralCall('GET', '/v1/me'),
        clearOnUnauthorized: false,
      );

  Future<Map<String, dynamic>> getCentralTelegramIdentity(int telegramId) async =>
      _decode(
        await _centralCall('GET', '/v1/identities/telegram/$telegramId'),
        clearOnUnauthorized: false,
      );

  Future<Map<String, dynamic>> updateCentralProfile({
    String? displayName,
    String? stream,
    String? subject,
  }) async => _decode(
        await _centralCall('PATCH', '/v1/me/profile', body: {
          if (displayName != null) 'display_name': displayName,
          if (stream != null) 'stream': stream,
          if (subject != null) 'subject': subject,
        }),
        clearOnUnauthorized: false,
      );

  Future<List<Map<String, dynamic>>> getCentralRecords(String kind) async {
    final all = <Map<String, dynamic>>[];
    var offset = 0;
    while (true) {
      final data = await _decode(
        await _centralCall(
          'GET',
          '/v1/records/$kind',
          queryParameters: {'limit': '100', 'offset': '$offset'},
        ),
        clearOnUnauthorized: false,
      );
      final items = (data['items'] as List<dynamic>?) ?? [];
      all.addAll(items.whereType<Map>().map((item) {
        final record = Map<String, dynamic>.from(item);
        final payload = Map<String, dynamic>.from(
          (record['payload'] as Map?)?.cast<String, dynamic>() ?? const {},
        );
        payload['recordId'] = record['id'];
        payload['id'] = record['external_id'] ?? record['id'];
        payload['createdAt'] = record['created_at'];
        return payload;
      }));
      if (items.length < 100) break;
      offset += items.length;
    }
    return all;
  }

  Stream<List<Map<String, dynamic>>> watchCentralRecords(
    String kind, {
    Duration interval = const Duration(seconds: 5),
  }) async* {
    var last = <Map<String, dynamic>>[];
    while (true) {
      try {
        last = await getCentralRecords(kind);
      } catch (_) {}
      yield last;
      await Future<void>.delayed(interval);
    }
  }

  Future<Map<String, dynamic>> createCentralRecord(
    String kind,
    Map<String, dynamic> payload, {
    String? externalId,
  }) async => _decode(
        await _centralCall('POST', '/v1/records/$kind', body: {
          'payload': payload,
          if (externalId != null) 'external_id': externalId,
        }),
        clearOnUnauthorized: false,
      );

  Future<List<Map<String, dynamic>>> getCentralChatMessages(String chatId) async {
    final all = <Map<String, dynamic>>[];
    var offset = 0;
    while (true) {
      final data = await _decode(
        await _centralCall(
          'GET',
          '/v1/chats/$chatId/messages',
          queryParameters: {'limit': '100', 'offset': '$offset'},
        ),
        clearOnUnauthorized: false,
      );
      final items = (data['items'] as List<dynamic>?) ?? [];
      all.addAll(items.whereType<Map>().map((item) {
        final record = Map<String, dynamic>.from(item);
        final payload = Map<String, dynamic>.from(
          (record['payload'] as Map?)?.cast<String, dynamic>() ?? const {},
        );
        payload['recordId'] = record['id'];
        payload['id'] = record['external_id'] ?? record['id'];
        payload['createdAt'] = record['created_at'];
        return payload;
      }));
      if (items.length < 100) break;
      offset += items.length;
    }
    return all;
  }

  Stream<List<Map<String, dynamic>>> watchCentralChatMessages(
    String chatId, {
    Duration interval = const Duration(seconds: 5),
  }) async* {
    var last = <Map<String, dynamic>>[];
    while (true) {
      try { last = await getCentralChatMessages(chatId); } catch (_) {}
      yield last;
      await Future<void>.delayed(interval);
    }
  }

  Future<int> getCentralUnreadCount() async {
    final data = await _decode(
      await _centralCall('GET', '/v1/chats/unread-count'),
      clearOnUnauthorized: false,
    );
    return (data['unread_count'] as num?)?.toInt() ?? 0;
  }

  Stream<int> watchCentralUnreadCount({
    Duration interval = const Duration(seconds: 8),
  }) async* {
    var last = 0;
    while (true) {
      try { last = await getCentralUnreadCount(); } catch (_) {}
      yield last;
      await Future<void>.delayed(interval);
    }
  }

  Future<Map<String, dynamic>> sendCentralMessage(
    String chatId,
    String messageText,
  ) async => _decode(
        await _centralCall(
          'POST',
          '/v1/chats/$chatId/messages',
          body: {'text': messageText},
        ),
        clearOnUnauthorized: false,
      );

  Future<Map<String, dynamic>> patchCentralRecord(
    String kind,
    String recordId,
    Map<String, dynamic> changes,
  ) async => _decode(
        await _centralCall(
          'PATCH',
          '/v1/records/$kind/$recordId',
          body: changes.containsKey('is_deleted')
              ? changes
              : {'payload': changes},
        ),
        clearOnUnauthorized: false,
      );

  Future<List<dynamic>> getCentralAdminUsers() async {
    final all = <dynamic>[];
    var offset = 0;
    while (true) {
      final data = await _decode(
        await _centralCall(
          'GET',
          '/v1/admin/users',
          queryParameters: {'limit': '100', 'offset': '$offset'},
        ),
        clearOnUnauthorized: false,
      );
      final items = (data['items'] as List<dynamic>?) ?? [];
      all.addAll(items);
      if (items.length < 100) break;
      offset += items.length;
    }
    return all;
  }

  Stream<List<Map<String, dynamic>>> watchCentralAdminUsers({
    Duration interval = const Duration(seconds: 5),
  }) async* {
    var last = <Map<String, dynamic>>[];
    while (true) {
      try {
        last = (await getCentralAdminUsers())
            .whereType<Map>()
            .map((item) => Map<String, dynamic>.from(item))
            .toList();
      } catch (_) {}
      yield last;
      await Future<void>.delayed(interval);
    }
  }

  Future<Map<String, dynamic>> setCentralUserRole({
    required String firebaseUid,
    required String role,
    String status = 'active',
    String? stream,
    String? subject,
  }) async => _decode(
        await _centralCall(
          'PATCH',
          '/v1/admin/users/firebase/$firebaseUid',
          body: {
            'role': role,
            'status': status,
            if (stream != null) 'stream': stream,
            if (subject != null) 'subject': subject,
          },
        ),
        clearOnUnauthorized: false,
      );

  Uri _uri(String path) {
    final normalizedPath = path.startsWith('/') ? path : '/$path';
    final raw = baseUrl.trim().replaceAll(RegExp(r'/+$'), '');
    final parsed = Uri.tryParse(raw);
    if (parsed != null && parsed.hasScheme && parsed.host.isNotEmpty) {
      return parsed.replace(path: normalizedPath);
    }
    if (raw.contains(':')) {
      return Uri.http(raw, normalizedPath);
    }
    return Uri.https(raw.isEmpty ? Uri.parse(ApiConfig.baseUrl).host : raw, normalizedPath);
  }

  Future<void> loadSavedSession() async {
    final prefs = await SharedPreferences.getInstance();
    final savedUrl = prefs.getString(_serverKey)?.trim() ?? '';
    if (savedUrl.isEmpty ||
        savedUrl.contains('127.0.0.1') ||
        savedUrl.contains('localhost')) {
      baseUrl = ApiConfig.baseUrl;
      await prefs.setString(_serverKey, baseUrl);
    } else {
      baseUrl = savedUrl;
    }
    token = prefs.getString(_tokenKey);
  }

  Future<void> saveServerUrl(String url) async {
    final cleaned = url.trim().replaceAll(RegExp(r'/+$'), '');
    baseUrl = cleaned.isEmpty ? ApiConfig.baseUrl : cleaned;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_serverKey, baseUrl);
  }

  Future<void> saveToken(String newToken) async {
    token = newToken;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_tokenKey, newToken);
  }

  Future<void> clearSession() async {
    token = null;
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_tokenKey);
  }

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        if (token != null && token!.isNotEmpty) 'Authorization': 'Bearer $token',
      };

  Future<http.Response> _run(Future<http.Response> Function() fn) async {
    try {
      return await fn().timeout(ApiConfig.requestTimeout);
    } on TimeoutException {
      throw ApiException(
        'انتهت مهلة الاتصال بالخادم. قد تكون الخدمة قيد الاستيقاظ، أعد المحاولة بعد ثوانٍ.',
      );
    } on SocketException {
      throw ApiException('تعذر الاتصال بالخادم. تحقق من اتصال الإنترنت.');
    } on http.ClientException {
      throw ApiException('فشل الاتصال بالخادم. تأكد من عنوان الخادم واتصال الإنترنت.');
    }
  }

  Future<Map<String, dynamic>> _decode(
    http.Response res, {
    bool clearOnUnauthorized = true,
  }) async {
    Map<String, dynamic> data = {};
    final bodyStr = utf8.decode(res.bodyBytes);
    if (bodyStr.trim().isNotEmpty) {
      try {
        final decoded = jsonDecode(bodyStr);
        if (decoded is Map<String, dynamic>) {
          data = decoded;
        }
      } catch (_) {
        if (res.statusCode >= 500) {
          throw ApiException(
            'الخادم غير متاح مؤقتاً (${res.statusCode})، يرجى المحاولة بعد لحظات.',
            statusCode: res.statusCode,
          );
        }
        throw ApiException('استجابة غير صالحة من الخادم (${res.statusCode}).', statusCode: res.statusCode);
      }
    }

    if (res.statusCode == 401) {
      if (clearOnUnauthorized) await clearSession();
      throw ApiException(
        data['error']?.toString() ??
            data['detail']?.toString() ??
            'انتهت صلاحية الجلسة، يرجى تسجيل الدخول مجدداً.',
        statusCode: 401,
      );
    }
    if (res.statusCode == 403) {
      throw ApiException(
        data['error']?.toString() ?? data['detail']?.toString() ?? 'غير مصرح لك بالوصول (الحساب محظور أو الصلاحية غير كافية).',
        statusCode: 403,
      );
    }
    if (res.statusCode == 404) {
      throw ApiException(
        data['error']?.toString() ?? data['detail']?.toString() ?? 'الحساب أو العنصر غير موجود. تأكد من بدء البوت عبر /start أولاً.',
        statusCode: 404,
      );
    }
    if (res.statusCode >= 400) {
      throw ApiException(
        data['error']?.toString() ?? data['detail']?.toString() ?? 'حدث خطأ في الخادم (${res.statusCode}).',
        statusCode: res.statusCode,
      );
    }
    return data;
  }

  /// مثل [_decode] لكن للاستجابات الثنائية (تنزيل ملفات): يعيد البايتات الخام
  /// عند 200، ويرمي [ApiException] برسالة عربية عند 401/403/404/500.
  Future<List<int>> _decodeBytes(http.Response res) async {
    if (res.statusCode == 200) {
      return res.bodyBytes;
    }
    String? serverMessage;
    final bodyStr = utf8.decode(res.bodyBytes);
    if (bodyStr.trim().isNotEmpty) {
      try {
        final decoded = jsonDecode(bodyStr);
        if (decoded is Map<String, dynamic>) {
          serverMessage = decoded['error']?.toString();
        }
      } catch (_) {
        // جسم الخطأ ليس JSON — نستخدم الرسائل الافتراضية أدناه.
      }
    }
    if (res.statusCode == 401) {
      await clearSession();
      throw ApiException(
        serverMessage ?? 'انتهت صلاحية الجلسة، يرجى تسجيل الدخول مجدداً.',
        statusCode: 401,
      );
    }
    if (res.statusCode == 403) {
      throw ApiException(
        serverMessage ?? 'غير مصرح لك بتنزيل هذا الملف.',
        statusCode: 403,
      );
    }
    if (res.statusCode == 404) {
      throw ApiException(serverMessage ?? 'الملف غير موجود.', statusCode: 404);
    }
    throw ApiException(
      serverMessage ?? 'تعذر تنزيل الملف (${res.statusCode}).',
      statusCode: res.statusCode,
    );
  }

  Future<bool> checkHealth() async {
    final res = await _run(() => http.get(_uri('/api/health')));
    final data = await _decode(res);
    return data['status'] == 'ok';
  }

  Future<String> requestTelegramLogin(String identifier) async {
    final res = await _run(
      () => http.post(
        _uri('/api/auth/request'),
        headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
        body: jsonEncode({'identifier': identifier.trim()}),
      ),
    );
    final data = await _decode(res);
    final sid = data['session_id']?.toString() ?? '';
    if (sid.isEmpty) {
      throw ApiException('لم يُرجع الخادم معرّف الجلسة (session_id).');
    }
    return sid;
  }

  Future<Map<String, dynamic>> checkAuthStatus(String sessionId) async {
    final res = await _run(
      () => http.get(_uri('/api/auth/status/$sessionId'), headers: {'Accept': 'application/json'}),
    );
    return _decode(res);
  }

  Future<Map<String, dynamic>> verifyCode(String sessionId, String code) async {
    final res = await _run(
      () => http.post(
        _uri('/api/auth/verify-code'),
        headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
        body: jsonEncode({'session_id': sessionId, 'code': code.trim()}),
      ),
    );
    return _decode(res);
  }

  /// v3.1: unused — data now lives in Firestore; do not call from UI.
  @Deprecated('v3.1: unused — data now lives in Firestore; do not call from UI.')
  Future<Map<String, dynamic>> submitRealName(String realName) async {
    final res = await _run(
      () => http.post(
        _uri('/api/onboarding/name'),
        headers: _headers,
        body: jsonEncode({'real_name': realName.trim()}),
      ),
    );
    return _decode(res);
  }

  /// v3.1: unused — data now lives in Firestore; do not call from UI.
  @Deprecated('v3.1: unused — data now lives in Firestore; do not call from UI.')
  Future<Map<String, dynamic>> getMe() async {
    final res = await _run(() => http.get(_uri('/api/me'), headers: _headers));
    return _decode(res);
  }

  Future<List<dynamic>> getFiles() async {
    final res = await _run(
      () async => http.get(
        _uri('/api/files'),
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          ...await buildFileHeaders(),
        },
      ),
    );
    final data = await _decode(res);
    return (data['files'] as List<dynamic>?) ?? [];
  }

  /// Uploads a file to the bot (POST /api/files, multipart). The bot
  /// stores it in the private Telegram channel and returns
  /// `{"ok": true}` — no file id, so callers that need the id
  /// re-list with [getFiles] and match the newest row.
  /// v3.1: file pipe — authenticates with the Firebase ID token when
  /// [firebaseTokenProvider] returns one, else the Telegram token.
  Future<Map<String, dynamic>> uploadFile({
    required String title,
    required String subject,
    required String category,
    required PlatformFile file,
  }) async {
    final fileBytes = await file.readAsBytes();
    final req = http.MultipartRequest('POST', _uri('/api/files'))
      ..headers.addAll(await buildFileHeaders())
      ..fields['title'] = title
      ..fields['subject'] = subject
      ..fields['category'] = category
      ..files.add(http.MultipartFile.fromBytes('file', fileBytes, filename: file.name));
    final res = await _run(() async => http.Response.fromStream(await req.send()));
    return _decode(res);
  }

  /// تنزيل ملف مشترك كبايتات خام.
  /// v3.1: file pipe — authenticates with the Firebase ID token when
  /// [firebaseTokenProvider] returns one, else the Telegram token.
  Future<List<int>> downloadFile(int fileId) async {
    final res = await _run(
      () async => http.get(
        _uri('/api/files/$fileId/download'),
        headers: {
          'Accept': 'application/json',
          ...await buildFileHeaders(),
        },
      ),
    );
    return _decodeBytes(res);
  }

}
