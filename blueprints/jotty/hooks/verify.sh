end=$(( $(date +%s) + 50 ))
until body=$(wget -q -T 5 -O - http://127.0.0.1:3000/api/health); do
  if [ "$(date +%s)" -ge "$end" ]; then
    echo "Jotty does not answer on port 3000" >&2
    exit 1
  fi
  sleep 3
done
case "$body" in
  *'"healthy"'*) echo "Jotty answers its health endpoint" ;;
  *)
    echo "port 3000 answers, but not with Jotty's healthy status" >&2
    exit 1
    ;;
esac
