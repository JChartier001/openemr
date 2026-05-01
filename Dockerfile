# Source-overlay deploy for Railway.
#
# Use the official openemr/openemr:flex image (same one the local
# docker-compose dev stack pins) and overlay this repo's source on
# top of it. The image's openemr.sh entrypoint handles composer
# install, npm install, gulp build, SSL cert generation, and
# auto_install.php — all reading from MYSQL_HOST/USER/PASS and
# OE_USER/OE_PASS env vars on the Railway service.
#
# .dockerignore keeps clinical-copilot/, docker/, .git/, vendor/,
# and node_modules/ out of the build context so the image's
# pre-built dependencies survive and are populated at first boot.

FROM openemr/openemr:flex@sha256:e4562b0c7d3f222ec8f72122ce00d10ffa93f559c38c00ab12c1355394c35d1c

COPY --chown=apache:apache . /var/www/localhost/htdocs/openemr/

# The openemr service has no Railway volume, so each new container
# starts with a fresh filesystem. The image's openemr.sh checks
# sites/default/sqlconf.php to decide whether to run auto_configure;
# if the file is missing it runs install, which crash-loops against
# the already-populated MariaDB. Write the file at build time with
# $config = 1 (signals "installed") so openemr.sh skips setup and
# the existing DB is used as-is. Connection params come from the
# Railway env vars (MYSQL_HOST etc) at runtime.
RUN <<'EOF'
cat > /var/www/localhost/htdocs/openemr/sites/default/sqlconf.php <<'PHPEOF'
<?php
$host  = getenv('MYSQL_HOST') ?: 'mariadb.railway.internal';
$port  = getenv('MYSQL_PORT') ?: '3306';
$login = getenv('MYSQL_USER') ?: 'openemr';
$pass  = getenv('MYSQL_PASS') ?: '';
$dbase = getenv('MYSQL_DATABASE') ?: 'openemr';

$sqlconf = [];
global $sqlconf;
$sqlconf["host"]   = $host;
$sqlconf["port"]   = $port;
$sqlconf["login"]  = $login;
$sqlconf["pass"]   = $pass;
$sqlconf["dbase"]  = $dbase;
$sqlconf["db_encoding"] = 'utf8mb4';
$sqlconf["disable_utf8_flag"] = false;

$config = 1;
PHPEOF
chown apache:apache /var/www/localhost/htdocs/openemr/sites/default/sqlconf.php
chmod 644 /var/www/localhost/htdocs/openemr/sites/default/sqlconf.php
EOF

EXPOSE 80
