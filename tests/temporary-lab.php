<?php
/** Shared filesystem and transport guards for the runner's synthetic fixtures. */
function wp_xp_test_temporary_path(string $path): bool
{
    $root = realpath('/tmp');
    return $root !== false &&
        realpath($path) === $path &&
        str_starts_with($path, rtrim($root, '/') . '/');
}
function wp_xp_test_database_host(string $host): bool
{
    if (preg_match('~^127\.0\.0\.1:([0-9]{1,5})$~D', $host, $match)) {
        return (int) $match[1] >= 1 && (int) $match[1] <= 65535;
    }
    if (!str_starts_with($host, 'localhost:')) {
        return false;
    }
    $socket = substr($host, strlen('localhost:'));
    return wp_xp_test_temporary_path($socket) && filetype($socket) === 'socket';
}
