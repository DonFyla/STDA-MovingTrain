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
