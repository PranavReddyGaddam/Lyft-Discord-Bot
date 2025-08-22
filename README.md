# Bay Wheels Discord Bot

A Discord bot that helps you find nearby Bay Wheels (Lyft bikeshare) stations in the San Francisco Bay Area using real-time data.

## Features

- 🚲 Find nearby Bay Wheels stations using the `/nearby` slash command
- 📍 Support for both addresses and GPS coordinates (lat,lon)
- 🔄 Real-time station data including available bikes, e-bikes, and docks
- 📏 Customizable search radius and result limits
- 🗺️ Direct links to Google Maps for station locations
- ⚡ Efficient caching to reduce API calls

## Setup

### 1. Install Dependencies

Make sure you have Python 3.8+ installed, then install the required packages:

```bash
pip install -r requirements.txt
```

### 2. Create Discord Bot

1. Go to [Discord Developer Portal](https://discord.com/developers/applications)
2. Create a new application
3. Go to the "Bot" section and create a bot
4. Copy the bot token
5. Enable the following bot permissions:
   - Send Messages
   - Use Slash Commands
   - Embed Links

### 3. Set Environment Variables

Copy `env_template.txt` to `.env` and fill in your values:

```bash
cp env_template.txt .env
```

Edit `.env` with your Discord bot token:
```
DISCORD_TOKEN=your_actual_bot_token_here
NOMINATIM_EMAIL=your_email@example.com
```

### 4. Invite Bot to Server

Generate an invite link with the following permissions:
- `applications.commands` (for slash commands)
- `bot` with permissions: Send Messages, Use Slash Commands, Embed Links

### 5. Run the Bot

```bash
python bot.py
```

## Usage

### `/nearby` Command

Find nearby Bay Wheels stations:

```
/nearby location:"address or lat,lon" radius_km:1.0 limit:5
```

**Parameters:**
- `location` (required): Address (e.g., "Union Square, San Francisco") or coordinates (e.g., "37.7749,-122.4194")
- `radius_km` (optional): Search radius in kilometers (0.2-10.0, default: 1.0)
- `limit` (optional): Maximum number of stations to show (1-10, default: 5)

**Examples:**
```
/nearby location:"Pier 39, San Francisco"
/nearby location:"37.7749,-122.4194" radius_km:2.0 limit:8
/nearby location:"Market Street, San Francisco" radius_km:0.5
```

## API Information

This bot uses the Bay Wheels GBFS (General Bikeshare Feed Specification) API to get real-time station data. The data includes:

- Station locations and names
- Available regular bikes and e-bikes
- Available docking spaces
- Station operational status

Geocoding is provided by OpenStreetMap's Nominatim service for converting addresses to coordinates.

## Troubleshooting

### Common Issues

1. **"I couldn't geocode that location"**
   - Try a more specific address
   - Use coordinates instead: `"37.7749,-122.4194"`

2. **"No stations found"**
   - Increase the search radius
   - Check if you're searching in the Bay Area

3. **Bot not responding**
   - Check if the bot is online and has proper permissions
   - Verify the DISCORD_TOKEN is correct

### Getting Help

If you encounter issues:
1. Check the bot's console output for error messages
2. Verify all environment variables are set correctly
3. Ensure your Discord bot has the required permissions

## Development

The bot is built with:
- [discord.py](https://github.com/Rapptz/discord.py) for Discord integration
- [aiohttp](https://docs.aiohttp.org/) for async HTTP requests
- Bay Wheels GBFS API for real-time bikeshare data
- OpenStreetMap Nominatim for geocoding

### Code Structure

- `bot.py` - Main bot file with all functionality
- `requirements.txt` - Python dependencies
- `env_template.txt` - Environment variables template

The bot includes intelligent caching:
- Station information: 24 hours (stations don't move often)
- Station status: 60 seconds (availability changes frequently)
- GBFS feeds: 6 hours (feed URLs are stable)
