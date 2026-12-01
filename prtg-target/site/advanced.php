<?php
// For the PRTG "HTTP Advanced" sensor.
// Requires header  X-Api-Key: <ADV_API_KEY>  (GET or POST; default key "secret123", set ADV_API_KEY in docker-compose.yml).
// Page contains "Service status: RUNNING".
$expected = getenv('ADV_API_KEY') ?: 'secret123';
$key = $_SERVER['HTTP_X_API_KEY'] ?? '';
if (!is_string($key) || !hash_equals($expected, $key)) { http_response_code(401); echo "Unauthorized"; exit; }
header('Content-Type: text/plain');
$method = preg_replace('/[^A-Z]/', '', $_SERVER['REQUEST_METHOD']);
echo "Service status: RUNNING\nMethod: {$method}\nTime: " . date('c') . "\n";
