# Postman starter setup

This workspace includes a local Postman starter setup for testing external crypto data providers used by `pplxcryptodesk`.

## What was added

- Collection: `postman/collections/crypto data providers/`
- Environment: `postman/environments/Crypto Data Providers.environment.yaml`

## How to use it

1. Open the **Crypto Data Providers** environment and fill in any secret values you need, especially `coinmarketcap_api_key`.
2. Use the **Crypto Data Providers** collection for quick external checks:
   - CoinMarketCap latest listings
   - CoinMarketCap quotes latest
   - Kraken public time
   - Kraken assets
   - Auth header placeholder
3. Start with the Kraken requests because they do not require credentials.
4. Update variables like `symbol`, `convert`, `listings_limit`, and `kraken_asset` in the environment to try other flows.

## Where to put secrets

Put secrets in the environment file values, not in request files. The starter environment already includes placeholders for:

- `coinmarketcap_api_key`
- `provider_api_key`
- `provider_api_token`

Keep request YAML files reusable by referencing variables such as `{{coinmarketcap_api_key}}` instead of hardcoding credentials.
