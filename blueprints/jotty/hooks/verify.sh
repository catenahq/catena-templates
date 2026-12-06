body=$(wget -q -T 20 -O - http://127.0.0.1:3000/api/health) || {
  echo "Jotty does not answer on port 3000" >&2
  exit 1
}
case "$body" in
  *'"healthy"'*) echo "Jotty answers its health endpoint" ;;
  *)
    echo "port 3000 answers, but not with Jotty's healthy status" >&2
    exit 1
    ;;
esac
