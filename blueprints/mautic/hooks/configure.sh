set -eu
# Mautic keeps its outgoing mail in config/local.php (mailer_dsn, mailer_from_email), which the
# web server's user owns: the kernel boots as that user, the way bin/console does.
run_php() {
  if [ "$(id -u)" = 0 ]; then
    su -s /bin/sh www-data -c php
  else
    php
  fi
}
run_php <<'PHP'
<?php
require '/var/www/html/vendor/autoload.php';
$reflection = new ReflectionClass(AppKernel::class);
$application = include dirname($reflection->getFileName(), 2) . '/app/console-application.php';
$kernel = $application->getKernel();
$kernel->boot();
$container = $kernel->getContainer();
$configurator = $container->get('mautic.configurator');
$params = $configurator->getParameters();
// The installer writes the site URL last: before it, local.php is not Mautic's to extend.
if (empty($params['site_url'])) {
  echo "catena: Mautic is not installed yet; the mail settings are left for the next deploy\n";
  exit(0);
}
// The server's relay as one address (blank with no relay), and the record of what was written
// last: an unchanged relay leaves the settings a person made in Mautic as they are.
$url = (string) getenv('SMTP_RELAY_URL');
$sender = (string) getenv('SMTP_RELAY_SENDER');
$recordFile = '/var/www/html/config/catena-mail-relay';
$last = is_file($recordFile) ? trim((string) file_get_contents($recordFile)) : null;
$record = sha1($url . '|' . $sender);
$change = null;
if ($url !== '' && $last !== $record) {
  $change = ['mailer_dsn' => $url];
  if ($sender !== '') {
    $change['mailer_from_email'] = $sender;
  }
} elseif ($url === '' && $last !== null) {
  $change = ['mailer_dsn' => 'smtp://localhost:1025'];
}
if ($change !== null) {
  $configurator->mergeParameters($change);
  $configurator->write();
  $container->get('mautic.helper.cache')->refreshConfig();
  if ($url !== '') {
    file_put_contents($recordFile, $record . "\n");
    echo "catena: Mautic sends its mail through the server's relay\n";
  } else {
    unlink($recordFile);
    echo "catena: Mautic's mail settings are back to their default\n";
  }
}
PHP
