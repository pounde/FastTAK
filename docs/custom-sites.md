# Custom Sites

FastTAK's Caddy can serve your own sites next to FastTAK's, on the same ports
80 and 443, with the same automatic certificates. Use it for an app that runs
in its own compose project but should sit behind FastTAK's proxy and login.

FastTAK generates its Caddyfile on every start, so edits to `tak/caddy/Caddyfile`
are lost. Put your sites in `caddy-sites/` in the deployment root instead: the
generated Caddyfile ends with

```
import /etc/caddy/sites.d/*.caddy
```

and Caddy reads that folder from `caddy-sites/`. Only files ending in `.caddy`
are loaded. The folder's contents are yours: git ignores them, and FastTAK's
backups do not include them.

## Adding a site

1. Make the new name resolve to the server. With the wildcard record the
   [deployment guide](lightsail-deployment.md#4-dns) recommends
   (`*.tak.example.com`), every name under it already does: use
   `app.tak.example.com` and skip this step. With per-service records, add an
   A record for the new name. A name outside the wildcard, such as
   `app.example.com`, needs its own record either way. Check with
   `dig +short app.tak.example.com`.
2. Put the app's containers on FastTAK's network so Caddy can reach them. In
   the app's compose file:

    ```yaml
    services:
      web:
        networks: [default, fasttak]
        # Publish nothing: Caddy is the only way in.
        ports: !reset []
    networks:
      fasttak:
        external: true
        name: fasttak_default   # `docker network ls` shows the real name
    ```

3. Write `caddy-sites/<name>.caddy`. To require a FastTAK login, copy the
   pattern FastTAK uses for Node-RED:

    ```
    app.tak.example.com {
        route {
            request_header -Remote-User
            request_header -Remote-Groups
            forward_auth ldap-proxy:8080 {
                uri /auth/verify?group=app_users
                copy_headers Remote-User Remote-Groups
            }
            reverse_proxy web:8080 {
                header_up -Authorization
            }
        }
    }
    ```

    Drop `?group=...` to admit every FastTAK user. The two `request_header`
    lines stop a client from sending its own identity headers through.

    For an app with its own login, such as CloudTAK, leave the FastTAK login
    out (see [Limits of the FastTAK login](#limits-of-the-fasttak-login)):

    ```
    app.tak.example.com {
        reverse_proxy web:8080
    }
    ```

4. Check the file, then load it without a restart. A reload that fails keeps
   the running configuration:

    ```bash
    docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile
    docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
    ```

A file Caddy cannot parse stops Caddy at the next start, which takes FastTAK's
web interfaces down with it. TAK clients connect to TAK Server directly and are
unaffected. Validate before restarting the stack.

## Direct mode

The steps above are for `DEPLOY_MODE=subdomain`, where Caddy gets a Let's
Encrypt certificate for each name. In `DEPLOY_MODE=direct` there is no public
DNS, so a site block needs `tls internal` (Caddy's own CA, as FastTAK's sites
use) and a way to be told apart from FastTAK's sites:

- **Another name on port 443**, if your clients can resolve it (a hosts file
  or internal DNS):

    ```
    https://app.internal {
        tls internal
        reverse_proxy web:8080
    }
    ```

- **Another port on `SERVER_ADDRESS`**. Caddy publishes only the ports in
  `docker-compose.direct.yml`, so publish the new one in your
  `docker-compose.override.yml`:

    ```
    https://192.168.1.10:9443 {
        tls internal
        reverse_proxy web:8080
    }
    ```

    ```yaml
    services:
      caddy:
        ports:
          - "9443:9443"
          - "9443:9443/udp"
    ```

    `./start.sh` lists the extra port under published ports as one it did not
    expect, and counts it as a failed check.

## Limits of the FastTAK login

`forward_auth ldap-proxy:8080` is HTTP Basic: the browser asks for a FastTAK
username and password and then sends them in the `Authorization` header of
every request. An app that puts its own token in that header (`Bearer ...`)
has its requests refused by the check, and `header_up -Authorization` would
strip the token before the app saw it. Either leave the FastTAK login off
that site and rely on the app's own (the second example above), or route the
paths that carry the app's token past `forward_auth` and keep the login on
the rest.

`ldap-proxy:8080` and the `fasttak_default` network are FastTAK internals. A
FastTAK release that renames them will break your site file; the release notes
will say so.
