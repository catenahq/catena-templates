end=$(( $(date +%s) + 50 ))
until body=$(wget -q -T 5 -O - http://127.0.0.1:3000/api/healthz); do
  if [ "$(date +%s)" -ge "$end" ]; then
    echo "Forgejo does not answer on port 3000" >&2
    exit 1
  fi
  sleep 3
done
case "$body" in
  *'"pass"'*) ;;
  *)
    echo "port 3000 answers, but not with Forgejo's passing health status" >&2
    exit 1
    ;;
esac
if [ -n "${OIDC_CLIENT_ID:-}" ]; then
  if ! forgejo admin auth list | awk 'NR > 1 {print $2}' | grep -qx Catena; then
    echo "Forgejo holds no Catena sign-in source" >&2
    exit 1
  fi
fi
echo "Forgejo answers and reads its database"
