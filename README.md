# Chess Academy Django Backend

This is the new Django monolith for Moving Train Chess Academy.

## Local Development

1. Copy environment variables:
   ```bash
   cp .env.example .env
   ```

2. Build and run with Docker Compose:
   ```bash
   docker compose up --build
   ```

3. Access the site at http://localhost:8000

4. Create a superuser:
   ```bash
   docker compose exec web python manage.py createsuperuser
   ```

## Running Tests

```bash
docker compose exec web python manage.py test
```

## Kenya points checkout

Set `POINT_PRICE_KES` to your approved whole-shilling price for one point and apply
the Django migrations. The Buy Points page will offer Kenya (KES) alongside
Nigeria (NGN). Kenyan packages use the existing bulk discounts, rounded to the
nearest shilling. Leave the setting unset to keep KES checkout disabled.

To suggest KES based on a visitor's IP country, download the GeoLite2 Country
MMDB from MaxMind and put it at `geoip/GeoLite2-Country.mmdb` next to the production
Compose file. Add `GEOIP_PATH=/app/geoip/GeoLite2-Country.mmdb` to the production
`.env`, then rebuild and recreate the web container. Compose mounts the directory
read-only. For a local Django process, set `GEOIP_PATH` to the local file path.
Refresh the database periodically and restart Django workers after replacing it.
[MaxMind GeoLite2 downloads](https://dev.maxmind.com/geoip/geolite2-free-geolocation-data/)

This assumes Nginx receives traffic directly or is configured to recover the
real client IP from its trusted upstream proxy. The app suggests KES for Kenya
and defaults to NGN when the country is unknown or unsupported. An explicit
currency choice takes precedence for the current session. IP geolocation is
approximate and does not control checkout eligibility or pricing.

Enable KES card and M-Pesa collections on the Flutterwave merchant account and
confirm both methods appear on its hosted checkout. Verify a KES payment from
checkout through point crediting with that account before launch. Once points
are credited, families can use them to book flexible classes.

## Deployment

Deployment is handled automatically via GitHub Actions on pushes to the `django-migration` branch.

Required GitHub secrets:
- `VPS_HOST`
- `VPS_USER`
- `VPS_SSH_KEY`
- `VPS_PORT` (optional, defaults to 22)
