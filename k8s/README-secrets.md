# Kubernetes secrets

Every Kubernetes Secret in this repository is a `*.sops.yaml` file encrypted with [SOPS](https://getsops.io) for the
cluster's age key. `roles/flux_bootstrap` keeps the key in the cluster as the Secret `flux-system/sops-age`, and
Flux decrypts a Secret as it applies it only in a Kustomization that says so: each one listed under
`k8s/clusters/<setup>/` must carry `decryption: {provider: sops, secretRef: {name: sops-age}}`. The Flux Operator's
own root Kustomization, which syncs that directory, decrypts nothing and substitutes nothing, so a Secret never goes
in the directory itself. Ansible's secrets stay in Ansible Vault (`group_vars/all/local.vault.yml`, git-ignored); never put a
Kubernetes Secret there.

Only the values are encrypted (`data`, `stringData`), so a diff shows which keys changed. A plaintext Secret
manifest is never committed: `.gitignore` blocks `k8s/**/*secret*.yaml` outside the safe kinds, gitleaks refuses one
anywhere under `k8s/`, and since gitleaks allows every `*.sops.yaml`, `scripts/ci/check-sops-staged.sh` refuses one
that was never encrypted, before it is committed (the pre-commit hook), before it is pushed and in CI.

## The key

One age key, for this cluster alone, in a file of its own: `~/.config/sops/age/homeserver.agekey`, mode 0600, with a
copy in the password manager. Flux gets the whole file, so it must never be a keyring holding other projects' keys.

```bash
mkdir -p ~/.config/sops/age && chmod 700 ~/.config/sops/age
age-keygen -o ~/.config/sops/age/homeserver.agekey && chmod 600 ~/.config/sops/age/homeserver.agekey
age-keygen -y ~/.config/sops/age/homeserver.agekey     # the public key: put it in .sops.yaml as `age:`
export SOPS_AGE_KEY_FILE=~/.config/sops/age/homeserver.agekey   # in the shell profile: sops on macOS reads no ~/.config
```

**A fork encrypts for its own key**: replace `.sops.yaml`'s recipient with yours, and make every Secret anew; this
repository's files decrypt only with its owner's key. Do it before the first Secret of your own: one made while
`.sops.yaml` names the owner can be read by the owner, and by you no more. `just deploy kubernetes` refuses a key that
neither `.sops.yaml` nor `local.yml`'s `sops_age_recipients` names.

## Making a Secret

Generate each password on the spot and never print it: the command below renders the Secret with kubectl, labels it
with its app's name (`tests/policy/test_k8s.py` wants every object under `k8s/apps/` labelled), and hands it to sops
on stdin, so the plaintext never touches the disk or the terminal. `--filename-override` makes sops apply
`.sops.yaml`'s rule for that path.

```bash
file=k8s/apps/nextcloud/nextcloud-db.sops.yaml
kubectl create secret generic nextcloud-db -n nextcloud --dry-run=client -o yaml \
  --from-literal=MYSQL_ROOT_PASSWORD="$(openssl rand -base64 24)" \
  --from-literal=MYSQL_DATABASE=nextcloud \
  --from-literal=MYSQL_USER=nextcloud \
  --from-literal=MYSQL_PASSWORD="$(openssl rand -base64 24)" \
  | kubectl label --local -f - app.kubernetes.io/name=nextcloud-db -o yaml \
  | sops --encrypt --input-type yaml --output-type yaml --filename-override "$file" /dev/stdin > "$file"
```

Then list the file in its directory's `kustomization.yaml` `resources`, and commit it. Edit one later with
`sops <file>`, which decrypts it into your editor and encrypts it again on save. Read one with `sops -d <file>`.

**One password in two Secrets**, as PhotoPrism's database password is (in `photoprism-db` and `photoprism`): generate
it once into a shell variable, use it in both commands, and unset it. It never reaches the disk or the terminal.

```bash
db_password="$(openssl rand -base64 24)"
file=k8s/apps/photoprism/photoprism-db.sops.yaml
kubectl create secret generic photoprism-db -n photoprism --dry-run=client -o yaml \
  --from-literal=MYSQL_ROOT_PASSWORD="$(openssl rand -base64 24)" \
  --from-literal=MYSQL_DATABASE=photoprism \
  --from-literal=MYSQL_USER=photoprism \
  --from-literal=MYSQL_PASSWORD="$db_password" \
  | kubectl label --local -f - app.kubernetes.io/name=photoprism-db -o yaml \
  | sops --encrypt --input-type yaml --output-type yaml --filename-override "$file" /dev/stdin > "$file"
file=k8s/apps/photoprism/photoprism.sops.yaml
kubectl create secret generic photoprism -n photoprism --dry-run=client -o yaml \
  --from-literal=PHOTOPRISM_ADMIN_PASSWORD="$(openssl rand -base64 24)" \
  --from-literal=PHOTOPRISM_DATABASE_PASSWORD="$db_password" \
  | kubectl label --local -f - app.kubernetes.io/name=photoprism -o yaml \
  | sops --encrypt --input-type yaml --output-type yaml --filename-override "$file" /dev/stdin > "$file"
unset db_password
```

Read a value afterwards, PhotoPrism's admin password say, with `sops -d --extract
'["data"]["PHOTOPRISM_ADMIN_PASSWORD"]' k8s/apps/photoprism/photoprism.sops.yaml | base64 -d` (kubectl writes the
values base64-encoded, under `data`), or set your own in its place.

## The Secrets the apps need

| File | Secret | Keys |
|---|---|---|
| `k8s/apps/nextcloud/nextcloud-db.sops.yaml` | `nextcloud/nextcloud-db` | `MYSQL_ROOT_PASSWORD`, `MYSQL_DATABASE` (`nextcloud`), `MYSQL_USER` (`nextcloud`), `MYSQL_PASSWORD` |
| `k8s/apps/photoprism/photoprism-db.sops.yaml` | `photoprism/photoprism-db` | `MYSQL_ROOT_PASSWORD`, `MYSQL_DATABASE` and `MYSQL_USER` both exactly `photoprism` (its Deployment names them), `MYSQL_PASSWORD` |
| `k8s/apps/photoprism/photoprism.sops.yaml` | `photoprism/photoprism` | `PHOTOPRISM_ADMIN_PASSWORD`, `PHOTOPRISM_DATABASE_PASSWORD` (equal to `photoprism-db`'s `MYSQL_PASSWORD`: above) |
| `k8s/apps/frigate/frigate.sops.yaml` | `frigate/frigate` | `FRIGATE_RTSP_PASSWORD` (the camera restreams' password, user `admin`), and the cameras' and MQTT's hosts and credentials as `FRIGATE_*` variables |
| `k8s/apps/media/filebrowser.sops.yaml` | `media/filebrowser` | `FILEBROWSER_ADMIN_PASSWORD`, `FILEBROWSER_JWT_TOKEN_SECRET` |

Every app reads its Secret with `envFrom`, so every key becomes an environment variable: the names matter to the
container. Until an app's Secret exists, its pods wait for it, and its Flux Kustomization does not become ready;
the other groups are not held up. A SOPS file the cluster cannot decrypt, encrypted for another age key, fails its
whole Flux Kustomization, every app of the group, and nothing else.

- **nextcloud-db**: `linuxserver/mariadb` treats `MYSQL_DATABASE`, `MYSQL_USER` and `MYSQL_PASSWORD` as all or
  none. The Nextcloud admin account is made in the web setup wizard: MySQL/MariaDB, database host `nextcloud-db`,
  database name and user as `MYSQL_DATABASE` and `MYSQL_USER` (`nextcloud`), and `MYSQL_PASSWORD` (`sops -d` reads
  it); the LinuxServer.io image reads no admin variables.
- **photoprism-db** and **photoprism**: PhotoPrism builds its database connection from `PHOTOPRISM_DATABASE_*`, the
  server, name and user set in its Deployment and the password from this Secret, so keep it equal to
  `photoprism-db`'s `MYSQL_PASSWORD`.
- **frigate**: its configuration names no camera and no address (this repository is public); Frigate expands
  `{FRIGATE_<NAME>}` in camera inputs and go2rtc streams from these variables. `FRIGATE_RTSP_PASSWORD` guards the
  restreams `frigate-rtsp` publishes on the LAN (`rtsp://admin:<password>@<LB_FRIGATE_IP>:8554/<camera>`): without
  it, any device on the network could watch every camera, so Frigate does not start until it is set.

## Rotating the age key

For when someone else may have read the key: its file, its copy, or the cluster's `flux-system/sops-age`, which the
VM backups hold too. The old ciphertext stays in this public repository's history, where the old key opens it for
good, so a new key alone closes nothing: every value is made anew, the CA's among them.

1. **A new key, the old one kept beside it until step 7.** Put the public half it prints in `.sops.yaml`, in place of
   the old one, and the new file in the password manager.

   ```bash
   cd ~/.config/sops/age && mv homeserver.agekey homeserver-old.agekey
   age-keygen -o homeserver.agekey && chmod 600 homeserver.agekey && age-keygen -y homeserver.agekey
   ```

2. **Every Secret made anew, and a new CA** (`scripts/runbooks/tls.md`, "Making a new CA"): `git ls-files
   'k8s/**/*.sops.yaml'` lists the files. Never by `sops updatekeys`, nor by `sops <file>` alone: both keep the data key
   the file's values are encrypted with, which the old age key opens in the git history, so the new values would be as
   readable as the old. `tests/policy/test_k8s.py` fails while a file names the old key, and cannot see that.

   The databases' and PhotoPrism's are made by the commands above, and FileBrowser's by:

   ```bash
   file=k8s/apps/media/filebrowser.sops.yaml
   kubectl create secret generic filebrowser -n media --dry-run=client -o yaml \
     --from-literal=FILEBROWSER_ADMIN_PASSWORD="$(openssl rand -base64 24)" \
     --from-literal=FILEBROWSER_JWT_TOKEN_SECRET="$(openssl rand -base64 48)" \
     | kubectl label --local -f - app.kubernetes.io/name=filebrowser -o yaml \
     | sops --encrypt --input-type yaml --output-type yaml --filename-override "$file" /dev/stdin > "$file"
   ```

   Frigate's keeps its hosts and names: this encrypts it under a new data key, and then `sops` opens it for the new
   passwords, each in base64 (`openssl rand -hex 16 | tr -d '\n' | base64` makes one). Only choose the cameras' and the
   MQTT broker's here; the devices get them in step 6.

   ```bash
   file=k8s/apps/frigate/frigate.sops.yaml
   git show HEAD:"$file" | SOPS_AGE_KEY_FILE=~/.config/sops/age/homeserver-old.agekey \
       sops -d --input-type yaml --output-type yaml /dev/stdin \
     | sops --encrypt --input-type yaml --output-type yaml --filename-override "$file" /dev/stdin > "$file"
   sops "$file"
   ```

3. **Merge, then `just deploy kubernetes` at once**, which replaces `sops-age`. Between the two Flux cannot decrypt: it
   reports those Kustomizations as not ready and leaves what runs alone. It tries again within ten minutes; go on once
   `kubectl get kustomizations -n flux-system` shows every one ready at the merge's commit.
4. **The databases' passwords.** MariaDB reads its Secret only when it first makes its data directory, and Nextcloud
   keeps the password in its own configuration, so each is told. In bash; no password reaches the screen:

   ```bash
   new() { kubectl get secret -n "$1" "$2" -o jsonpath="{.data.$3}" | base64 -d; }   # a value of the new Secret
   alter() { printf "ALTER USER '%s'@'%s' IDENTIFIED BY '%s';\n" "$1" "$2" "$(new "$3" "$3-db" "$4")"; }

   { new nextcloud nextcloud-db MYSQL_PASSWORD; echo; } | kubectl exec -i -n nextcloud deploy/nextcloud -- \
     sh -c 'read -r password; occ config:system:set dbpassword --value="$password"'
   { alter nextcloud % nextcloud MYSQL_PASSWORD; alter root % nextcloud MYSQL_ROOT_PASSWORD; } \
     | kubectl exec -i -n nextcloud deploy/nextcloud-db -- mariadb -uroot

   { alter photoprism % photoprism MYSQL_PASSWORD; alter root % photoprism MYSQL_ROOT_PASSWORD
     alter root localhost photoprism MYSQL_ROOT_PASSWORD; } \
     | kubectl exec -i -n photoprism deploy/photoprism-db -- \
       sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot'
   ```

   Inside its own pod, Nextcloud's database lets root in without a password, as its image sets it up. PhotoPrism's asks
   for the old one, which the pod still has in its environment from when it started. "Access denied" on a second run
   means that the first one worked. On the first it means that the pod has restarted since step 3: read the old one with
   the old key, then, and give it in place of `$MYSQL_ROOT_PASSWORD`:

   ```bash
   git show <commit before the rotation>:k8s/apps/photoprism/photoprism-db.sops.yaml \
     | SOPS_AGE_KEY_FILE=~/.config/sops/age/homeserver-old.agekey \
       sops -d --input-type yaml --output-type yaml --extract '["data"]["MYSQL_ROOT_PASSWORD"]' /dev/stdin | base64 -d
   ```

5. **Restart what reads its Secret as it starts**, then PhotoPrism's admin password, which its Secret gives only to a
   new library: type the new Secret's (read it as above). FileBrowser takes its admin password anew at every start, and
   its new token secret signs everyone out.

   ```bash
   kubectl rollout restart -n nextcloud deploy/nextcloud-db deploy/nextcloud
   kubectl rollout restart -n media deploy/filebrowser
   kubectl rollout restart -n photoprism deploy/photoprism-db deploy/photoprism
   kubectl rollout status -n photoprism deploy/photoprism-db && kubectl rollout status -n photoprism deploy/photoprism \
     && kubectl exec -it -n photoprism deploy/photoprism -- photoprism passwd admin
   ```

6. **The cameras and the MQTT broker**: set the new passwords on the devices, then at once `kubectl rollout restart -n
   frigate deploy/frigate`, which has the old ones until then and records nothing from a device that has changed.
   Whatever plays Frigate's restreams needs `FRIGATE_RTSP_PASSWORD`'s new value.
7. **The new CA on every device, and the old one off it**: whoever holds the old CA's key can still sign any name under
   the domain for a device that trusts it. cert-manager signs nothing anew for a changed CA, so first delete the
   certificate; both lines after it must print the same fingerprint before a device gets the new CA
   (`scripts/runbooks/tls.md`):

   ```bash
   kubectl delete secret -n traefik wildcard-tls && sleep 30
   kubectl get secret -n traefik wildcard-tls -o jsonpath='{.data.ca\.crt}' | base64 -d \
     | openssl x509 -noout -fingerprint -sha256
   sops -d --extract '["data"]["tls.crt"]' k8s/infrastructure/tls/homeserver-ca.sops.yaml | base64 -d \
     | openssl x509 -noout -fingerprint -sha256
   ```

8. **The old key**: delete `homeserver-old.agekey`, and its copy in the password manager once the last VM backup from
   before the rotation is gone, four weeks with this repo's backup job. A worker restored from one has the databases'
   old passwords, so steps 4 and 5 are done again, PhotoPrism's with the old root password.
