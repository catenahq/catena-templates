set -eu
SOURCE=Catena

# A deploy ends before the server's own start does: wait until the command line
# reaches the database.
end=$(( $(date +%s) + 240 ))
until forgejo admin auth list >/dev/null 2>&1; do
  if [ "$(date +%s)" -ge "$end" ]; then
    echo "Forgejo does not reach its database" >&2
    exit 1
  fi
  sleep 5
done

# The local administrator is the break-glass account. It is made once; its password
# stays whatever a person set afterwards.
if forgejo admin user list --admin | awk 'NR > 1 {print $2}' | grep -qx catena-admin; then
  admin=ok-exists
else
  forgejo admin user create --admin --username catena-admin --email "$ADMIN_EMAIL" \
    --password "$ADMIN_PASSWORD" --must-change-password=false >/dev/null
  admin=created
fi

# The sign-in source follows the values the settings sync writes: absent until its
# first pass. An existing source is updated, so a rotated secret reaches it.
if [ -z "${OIDC_CLIENT_ID:-}" ] || [ -z "${OIDC_CLIENT_SECRET:-}" ] || [ -z "${OIDC_ISSUER_URL:-}" ]; then
  signin=not-set
else
  id=$(forgejo admin auth list | awk -v name="$SOURCE" 'NR > 1 && $2 == name {print $1}')
  if [ -n "$id" ]; then
    verb="update-oauth --id $id"
    signin=updated
  else
    verb="add-oauth"
    signin=configured
  fi
  # shellcheck disable=SC2086
  forgejo admin auth $verb --name "$SOURCE" --provider openidConnect \
    --key "$OIDC_CLIENT_ID" --secret "$OIDC_CLIENT_SECRET" \
    --auto-discover-url "${OIDC_ISSUER_URL%/}/.well-known/openid-configuration" \
    --scopes openid --scopes profile --scopes email >/dev/null
fi
echo "OK admin=$admin signin=$signin"
