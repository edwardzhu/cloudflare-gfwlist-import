# Cloudflare-GFWList-Import

The goal of this project is to import GFWList file from https://github.com/gfwlist/gfwlist to Cloudflare Routes of the given tunnel. This script will download and parse the GFWList, then send the data to Cloudflare's API to create or update the rules in your route.

### Requirement

1. Python 3.x
2. Cloudflare API Key (https://dash.cloudflare.com/profile/api-tokens
3. Cloudflare Tunnel ID (https://dash.cloudflare.com/tunnels/manage)
4. GFWList file (https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt)



### Usage

```bash
python main.py <domain> <tunnel-id> <api-key>
```

Example:

```bash
python main.py example.com abc123 def456
```
