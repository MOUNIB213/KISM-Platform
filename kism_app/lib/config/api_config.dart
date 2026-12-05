class ApiConfig {
  ApiConfig._();

  static const String baseUrl = String.fromEnvironment(
    'KISM_BOT_API_URL',
    defaultValue: 'https://YOUR-KISM-TELEGRAM-CLOUD-RUN-URL.run.app',
  );
  static const String centralApiBaseUrl = String.fromEnvironment(
    'KISM_CENTRAL_API_URL',
    defaultValue: 'https://YOUR-KISM-API-CLOUD-RUN-URL.run.app',
  );
  static const Duration requestTimeout = Duration(seconds: 25);
  static const Duration pollInterval = Duration(seconds: 2);
}
