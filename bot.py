# bot.py
"""
Discord bot to find nearby Bay Wheels bikes (Lyft Bay Area bikeshare).
- Uses GBFS (live station status) from Bay Wheels
- Geocodes addresses via OpenStreetMap Nominatim (or accept lat,lon directly)
- Slash command: /nearby location:"address or lat,lon" radius_km:float=1.0 limit:int=5

Setup:
  pip install discord.py aiohttp python-dotenv
  export DISCORD_TOKEN="your_bot_token"
  # Optional but polite for Nominatim:
  export NOMINATIM_EMAIL="you@example.com"

Run:
  python bot.py
"""

import os
import math
import asyncio
import time
from typing import Dict, Tuple, List, Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

# Load environment variables
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv is optional

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
NOMINATIM_EMAIL = os.getenv("NOMINATIM_EMAIL", "")
GBFS_INDEX = "https://gbfs.baywheels.com/gbfs/gbfs.json"

INTENTS = discord.Intents.default()
INTENTS.message_content = True  # Enable reading message content
BOT = commands.Bot(command_prefix="!", intents=INTENTS)

# --- Simple caches (in-memory) ---
_station_info_cache: Dict = {}
_station_info_fetched_at: float = 0.0
_station_status_cache: Dict = {}
_station_status_fetched_at: float = 0.0
_feeds_cache: Dict[str, str] = {}  # feed_name -> url
_feeds_fetched_at: float = 0.0

SESSION: Optional[aiohttp.ClientSession] = None

# ---------- Utilities ----------
def haversine_km(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points in km."""
    R = 6371.0088
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 2 * R * math.asin(math.sqrt(h))

def parse_latlon(text: str) -> Optional[Tuple[float, float]]:
    try:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 2:
            return None
        lat, lon = float(parts[0]), float(parts[1])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return (lat, lon)
    except Exception:
        return None

# ---------- HTTP helpers ----------
async def get_session() -> aiohttp.ClientSession:
    global SESSION
    if SESSION is None or SESSION.closed:
        headers = {"User-Agent": f"BayWheelsDiscordBot/1.0 ({NOMINATIM_EMAIL})"} if NOMINATIM_EMAIL else {"User-Agent": "BayWheelsDiscordBot/1.0"}
        SESSION = aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=15))
    return SESSION

async def fetch_json(url: str) -> dict:
    s = await get_session()
    try:
        async with s.get(url) as r:
            r.raise_for_status()
            return await r.json()
    except aiohttp.ClientError as e:
        raise RuntimeError(f"Failed to fetch data from {url}: {e}")
    except asyncio.TimeoutError:
        raise RuntimeError(f"Timeout while fetching data from {url}")

# ---------- GBFS fetchers ----------
async def get_feeds() -> Dict[str, str]:
    global _feeds_cache, _feeds_fetched_at
    now = time.time()
    if _feeds_cache and (now - _feeds_fetched_at) < 6 * 60 * 60:  # 6h
        return _feeds_cache

    data = await fetch_json(GBFS_INDEX)
    # Prefer English feeds; fallback to first available
    feeds_by_lang = data.get("data", {})
    feeds = feeds_by_lang.get("en") or next(iter(feeds_by_lang.values()), [])
    out = {}
    for item in feeds.get("feeds", []):
        out[item["name"]] = item["url"]
    _feeds_cache = out
    _feeds_fetched_at = now
    return out

async def get_station_information() -> Dict[str, dict]:
    global _station_info_cache, _station_info_fetched_at
    now = time.time()
    if _station_info_cache and (now - _station_info_fetched_at) < 24 * 60 * 60:
        return _station_info_cache

    feeds = await get_feeds()
    info_url = feeds.get("station_information")
    if not info_url:
        raise RuntimeError("GBFS station_information feed not found.")
    data = await fetch_json(info_url)
    stations = data.get("data", {}).get("stations", [])
    _station_info_cache = {s["station_id"]: s for s in stations}
    _station_info_fetched_at = now
    return _station_info_cache

async def get_station_status() -> Dict[str, dict]:
    global _station_status_cache, _station_status_fetched_at
    now = time.time()
    if _station_status_cache and (now - _station_status_fetched_at) < 60:  # refresh every 60s
        return _station_status_cache

    feeds = await get_feeds()
    status_url = feeds.get("station_status")
    if not status_url:
        raise RuntimeError("GBFS station_status feed not found.")
    data = await fetch_json(status_url)
    statuses = data.get("data", {}).get("stations", [])
    _station_status_cache = {s["station_id"]: s for s in statuses}
    _station_status_fetched_at = now
    return _station_status_cache

# ---------- Geocoding ----------
async def geocode(query: str) -> Optional[Tuple[float, float, str]]:
    # If the user gave lat,lon, just use it.
    ll = parse_latlon(query)
    if ll:
        return (ll[0], ll[1], f"{ll[0]:.5f},{ll[1]:.5f}")

    # Otherwise use Nominatim (public OSM geocoder). Be gentle: one request per user query.
    params = {
        "q": query,
        "format": "json",
        "limit": 1,
        "addressdetails": 0,
    }
    # Nominatim usage policy recommends a valid UA and optional email contact
    s = await get_session()
    async with s.get("https://nominatim.openstreetmap.org/search", params=params) as r:
        if r.status != 200:
            return None
        results = await r.json()
        if not results:
            return None
        item = results[0]
        lat, lon = float(item["lat"]), float(item["lon"])
        disp = item.get("display_name", f"{lat:.5f},{lon:.5f}")
        return (lat, lon, disp)

# ---------- Core search ----------
async def find_nearby(lat: float, lon: float, radius_km: float, limit: int) -> List[dict]:
    info = await get_station_information()
    status = await get_station_status()

    results = []
    for sid, s_info in info.items():
        st = status.get(sid)
        if not st:
            continue
        slat, slon = s_info["lat"], s_info["lon"]
        dist = haversine_km((lat, lon), (slat, slon))
        if dist <= radius_km:
            results.append({
                "station_id": sid,
                "name": s_info["name"],
                "lat": slat,
                "lon": slon,
                "distance_km": dist,
                "bikes": st.get("num_bikes_available", 0),
                "ebikes": st.get("num_ebikes_available", 0),
                "docks": st.get("num_docks_available", 0),
                "is_installed": st.get("is_installed", 1),
                "is_renting": st.get("is_renting", 1),
                "is_returning": st.get("is_returning", 1),
                "last_reported": st.get("last_reported"),
            })

    # If none within radius, expand search by picking closest regardless of radius
    if not results:
        # compute all, sort by dist, take limit
        for sid, s_info in info.items():
            st = status.get(sid)
            if not st:
                continue
            slat, slon = s_info["lat"], s_info["lon"]
            dist = haversine_km((lat, lon), (slat, slon))
            results.append({
                "station_id": sid,
                "name": s_info["name"],
                "lat": slat,
                "lon": slon,
                "distance_km": dist,
                "bikes": st.get("num_bikes_available", 0),
                "ebikes": st.get("num_ebikes_available", 0),
                "docks": st.get("num_docks_available", 0),
                "is_installed": st.get("is_installed", 1),
                "is_renting": st.get("is_renting", 1),
                "is_returning": st.get("is_returning", 1),
                "last_reported": st.get("last_reported"),
            })

    results.sort(key=lambda r: r["distance_km"])
    return results[:limit]

# ---------- Discord commands ----------
@BOT.event
async def on_ready():
    try:
        # First try global sync
        synced = await BOT.tree.sync()
        print(f"🤖 Logged in as {BOT.user} (ID: {BOT.user.id})")
        print(f"📡 Synced {len(synced)} slash command(s) globally")
        
        # Also sync to all guilds the bot is in (faster for testing)
        for guild in BOT.guilds:
            try:
                guild_synced = await BOT.tree.sync(guild=guild)
                print(f"📡 Synced {len(guild_synced)} command(s) to {guild.name}")
            except Exception as guild_e:
                print(f"❌ Failed to sync to {guild.name}: {guild_e}")
        
        print("🚲 Bay Wheels Discord Bot is ready!")
    except Exception as e:
        print("❌ Slash command sync failed:", e)

@BOT.tree.command(name="nearby", description="Find nearby Bay Wheels bikes. Input an address or lat,lon.")
@app_commands.describe(
    location='Address (e.g., "San Pedro Square, San Jose") or "lat,lon" (e.g., "37.7749,-122.4194")',
    radius_km="Search radius in kilometers (default 1.0).",
    limit="Max stations to show (default 5)."
)
async def nearby(interaction: discord.Interaction, location: str, radius_km: Optional[float] = 1.0, limit: Optional[int] = 10):
    print(f"🔍 Command received from {interaction.user} in {interaction.guild.name}")
    print(f"📍 Location: {location}, Radius: {radius_km}, Limit: {limit}")
    await interaction.response.defer(thinking=True)

    # Sanity caps
    radius_km = max(0.2, min(radius_km or 1.0, 10.0))
    limit = max(1, min(limit or 5, 10))

    try:
        g = await geocode(location)
        if not g:
            embed = discord.Embed(
                title="❌ Location Not Found", 
                description="I couldn't find that location. Try:\n• A more specific address\n• Using coordinates like `37.7749,-122.4194`\n• Adding city/state to your search",
                color=discord.Color.red()
            )
            await interaction.followup.send(embed=embed)
            return

        lat, lon, display = g
        hits = await find_nearby(lat, lon, radius_km, limit)

        embed = discord.Embed(
            title="🚲 Bay Wheels nearby",
            description=f"**Search center:** {display}\n**Radius:** {radius_km:.1f} km • **Showing:** {len(hits)}",
            color=discord.Color.blue()
        )

        if not hits:
            embed.add_field(
                name="No stations found", 
                value=f"No Bay Wheels stations found within {radius_km:.1f} km. Try increasing the radius or searching in the Bay Area.", 
                inline=False
            )
            embed.color = discord.Color.orange()
            await interaction.followup.send(embed=embed)
            return

        for r in hits:
            status_bits = []
            if not r["is_installed"]:
                status_bits.append("Not installed")
            if not r["is_renting"]:
                status_bits.append("Not renting")
            if not r["is_returning"]:
                status_bits.append("Not returning")
            status_str = " | ".join(status_bits) if status_bits else "Active"

            # Add status emoji
            status_emoji = "🔴" if status_bits else "🟢"
            
            # Highlight if no bikes available
            bike_display = f"**{r['bikes']}**" if r['bikes'] > 0 else f"~~{r['bikes']}~~"
            ebike_display = f"**{r['ebikes']}**" if r['ebikes'] > 0 else f"~~{r['ebikes']}~~"

            maps_link = f"https://www.google.com/maps/search/?api=1&query={r['lat']},{r['lon']}"
            value = (
                f"📍 Distance: **{r['distance_km']:.2f} km**\n"
                f"🚲 Bikes: {bike_display} (e-bikes: {ebike_display})\n"
                f"🅿️ Docks: **{r['docks']}**\n"
                f"{status_emoji} Status: {status_str}\n"
                f"[📍 Open in Maps]({maps_link})"
            )
            embed.add_field(name=r["name"], value=value, inline=False)

        # Add footer with last update info
        embed.set_footer(text="Data from Bay Wheels GBFS • Updates every 60 seconds")
        await interaction.followup.send(embed=embed)

    except Exception as e:
        error_embed = discord.Embed(
            title="❌ Error", 
            description=f"Something went wrong: {str(e)}\n\nPlease try again in a moment.",
            color=discord.Color.red()
        )
        await interaction.followup.send(embed=error_embed)
        print(f"Error in nearby command: {e}")

# ---------- Message-based keyword commands ----------
@BOT.event
async def on_message(message):
    # Don't respond to the bot's own messages
    if message.author == BOT.user:
        return
    
    # Process regular commands first
    await BOT.process_commands(message)
    
    # Convert message to lowercase for keyword matching
    content = message.content.lower().strip()
    
    # Keywords that trigger nearby search
    nearby_keywords = [
        "bikes near", "bike near", "nearby bikes", "nearby stations", 
        "find bikes", "find stations", "lyft near", "bay wheels near",
        "bikes around", "stations around", "closest bikes", "closest stations"
    ]
    
    # Check if message contains any nearby keywords
    if any(keyword in content for keyword in nearby_keywords):
        await handle_nearby_keyword(message)
    
    # Help keywords
    elif any(word in content for word in ["bike help", "lyft help", "bot help", "how to use"]):
        await handle_help_keyword(message)
    
    # Status keywords
    elif any(word in content for word in ["bike status", "bot status", "is bot working"]):
        await handle_status_keyword(message)
    
    # Custom fetch command for specific San Jose stations
    elif "fetch" in content:
        await handle_fetch_keyword(message)

async def handle_nearby_keyword(message):
    """Handle keyword-based nearby requests"""
    print(f"🔍 Keyword command from {message.author} in {message.guild.name}: {message.content}")
    
    # Try to extract location from the message
    content = message.content
    location = extract_location_from_message(content)
    
    if not location:
        embed = discord.Embed(
            title="🚲 Bay Wheels Search",
            description="I can help you find nearby bikes! Please include a location:\n\n"
                       "**Examples:**\n"
                       "• `bikes near Union Square`\n"
                       "• `find stations around Pier 39`\n"
                       "• `nearby bikes 37.7749,-122.4194`\n"
                       "• `lyft near San Francisco`",
            color=discord.Color.blue()
        )
        await message.reply(embed=embed)
        return
    
    # Use the existing nearby search logic
    try:
        g = await geocode(location)
        if not g:
            embed = discord.Embed(
                title="❌ Location Not Found", 
                description=f"I couldn't find '{location}'. Try:\n• A more specific address\n• Using coordinates like `37.7749,-122.4194`\n• Adding city/state to your search",
                color=discord.Color.red()
            )
            await message.reply(embed=embed)
            return

        lat, lon, display = g
        hits = await find_nearby(lat, lon, 1.0, 5)  # Default 1km radius, 5 results

        embed = discord.Embed(
            title="🚲 Bay Wheels nearby",
            description=f"**Search center:** {display}\n**Radius:** 1.0 km • **Showing:** {len(hits)}",
            color=discord.Color.blue()
        )

        if not hits:
            embed.add_field(
                name="No stations found", 
                value="No Bay Wheels stations found within 1.0 km. Try a different location in the Bay Area.", 
                inline=False
            )
            embed.color = discord.Color.orange()
            await message.reply(embed=embed)
            return

        for r in hits:
            status_bits = []
            if not r["is_installed"]:
                status_bits.append("Not installed")
            if not r["is_renting"]:
                status_bits.append("Not renting")
            if not r["is_returning"]:
                status_bits.append("Not returning")
            status_str = " | ".join(status_bits) if status_bits else "Active"

            # Add status emoji
            status_emoji = "🔴" if status_bits else "🟢"
            
            # Highlight if no bikes available
            bike_display = f"**{r['bikes']}**" if r['bikes'] > 0 else f"~~{r['bikes']}~~"
            ebike_display = f"**{r['ebikes']}**" if r['ebikes'] > 0 else f"~~{r['ebikes']}~~"

            maps_link = f"https://www.google.com/maps/search/?api=1&query={r['lat']},{r['lon']}"
            value = (
                f"📍 Distance: **{r['distance_km']:.2f} km**\n"
                f"🚲 Bikes: {bike_display} (e-bikes: {ebike_display})\n"
                f"🅿️ Docks: **{r['docks']}**\n"
                f"{status_emoji} Status: {status_str}\n"
                f"[📍 Open in Maps]({maps_link})"
            )
            embed.add_field(name=r["name"], value=value, inline=False)

        # Add footer with last update info
        embed.set_footer(text="Data from Bay Wheels GBFS • Updates every 60 seconds")
        await message.reply(embed=embed)

    except Exception as e:
        error_embed = discord.Embed(
            title="❌ Error", 
            description=f"Something went wrong: {str(e)}\n\nPlease try again in a moment.",
            color=discord.Color.red()
        )
        await message.reply(embed=error_embed)
        print(f"Error in keyword nearby command: {e}")

async def handle_help_keyword(message):
    """Handle help requests"""
    embed = discord.Embed(
        title="🚲 Bay Wheels Bot Help",
        description="I can help you find nearby Bay Wheels bikeshare stations!",
        color=discord.Color.blue()
    )
    embed.add_field(
        name="🔍 Search Commands",
        value="• `bikes near [location]`\n"
              "• `find stations around [location]`\n"
              "• `nearby bikes [location]`\n"
              "• `lyft near [location]`",
        inline=False
    )
    embed.add_field(
        name="📍 Location Examples",
        value="• `bikes near Union Square, SF`\n"
              "• `stations around Pier 39`\n"
              "• `nearby bikes 37.7749,-122.4194`",
        inline=False
    )
    embed.add_field(
        name="ℹ️ Other Commands",
        value="• `fetch` - Check specific San Jose stations\n"
              "• `bike help` - Show this help\n"
              "• `bot status` - Check if bot is working",
        inline=False
    )
    await message.reply(embed=embed)

async def handle_status_keyword(message):
    """Handle status requests"""
    try:
        # Quick test of the Bay Wheels API
        feeds = await get_feeds()
        embed = discord.Embed(
            title="✅ Bot Status",
            description="Bay Wheels bot is working correctly!",
            color=discord.Color.green()
        )
        embed.add_field(
            name="🌐 API Status",
            value=f"Connected to Bay Wheels API\n{len(feeds)} data feeds available",
            inline=False
        )
        embed.add_field(
            name="💾 Cache Status",
            value=f"Station info: {'✅ Cached' if _station_info_cache else '⏳ Not cached'}\n"
                  f"Station status: {'✅ Cached' if _station_status_cache else '⏳ Not cached'}",
            inline=False
        )
    except Exception as e:
        embed = discord.Embed(
            title="⚠️ Bot Status",
            description="Bot is running but API connection has issues",
            color=discord.Color.orange()
        )
        embed.add_field(name="Error", value=str(e), inline=False)
    
    await message.reply(embed=embed)

async def handle_fetch_keyword(message):
    """Handle fetch command for specific San Jose stations"""
    print(f"🎯 Fetch command from {message.author} in {message.guild.name}")
    
    # Define the specific stations you want to monitor
    target_stations = [
        "4th St at San Carlos St",
        "9th St at San Fernando St", 
        "San Pedro Square",
        "Devine St at San Pedro St",
        "San Fernando St at 7th St"
    ]
    
    try:
        # Get all station info and status
        info = await get_station_information()
        status = await get_station_status()
        
        # Find matching stations
        found_stations = []
        for station_id, station_info in info.items():
            station_name = station_info.get("name", "")
            
            # Check if this station matches any of our target stations
            for target in target_stations:
                if target.lower() in station_name.lower():
                    st = status.get(station_id)
                    if st:
                        found_stations.append({
                            "station_id": station_id,
                            "name": station_name,
                            "lat": station_info["lat"],
                            "lon": station_info["lon"],
                            "bikes": st.get("num_bikes_available", 0),
                            "ebikes": st.get("num_ebikes_available", 0),
                            "docks": st.get("num_docks_available", 0),
                            "is_installed": st.get("is_installed", 1),
                            "is_renting": st.get("is_renting", 1),
                            "is_returning": st.get("is_returning", 1),
                            "last_reported": st.get("last_reported"),
                        })
                    break
        
        # Create embed with results
        embed = discord.Embed(
            title="🎯 San Jose Station Status",
            description=f"Custom station monitoring • Found {len(found_stations)} stations",
            color=discord.Color.green()
        )
        
        if not found_stations:
            embed.add_field(
                name="❌ No stations found",
                value="Could not find the specified stations. They might be offline or have different names.",
                inline=False
            )
            embed.color = discord.Color.red()
        else:
            for station in found_stations:
                # Status indicators
                status_bits = []
                if not station["is_installed"]:
                    status_bits.append("Not installed")
                if not station["is_renting"]:
                    status_bits.append("Not renting")
                if not station["is_returning"]:
                    status_bits.append("Not returning")
                status_str = " | ".join(status_bits) if status_bits else "Active"
                status_emoji = "🔴" if status_bits else "🟢"
                
                # Bike availability with emphasis
                bike_display = f"**{station['bikes']}**" if station['bikes'] > 0 else f"~~{station['bikes']}~~"
                ebike_display = f"**{station['ebikes']}**" if station['ebikes'] > 0 else f"~~{station['ebikes']}~~"
                
                # Maps link
                maps_link = f"https://www.google.com/maps/search/?api=1&query={station['lat']},{station['lon']}"
                
                # Station field
                value = (
                    f"🚲 Bikes: {bike_display} (e-bikes: {ebike_display})\n"
                    f"🅿️ Docks: **{station['docks']}**\n"
                    f"{status_emoji} Status: {status_str}\n"
                    f"[📍 Open in Maps]({maps_link})"
                )
                
                embed.add_field(name=station["name"], value=value, inline=True)
        
        # Add footer
        embed.set_footer(text="Custom San Jose stations • Data updates every 60 seconds")
        await message.reply(embed=embed)
        
    except Exception as e:
        error_embed = discord.Embed(
            title="❌ Fetch Error",
            description=f"Could not fetch station data: {str(e)}",
            color=discord.Color.red()
        )
        await message.reply(embed=error_embed)
        print(f"Error in fetch command: {e}")

def extract_location_from_message(content):
    """Extract location from natural language message"""
    content = content.lower()
    
    # Common patterns to extract location
    patterns = [
        r'(?:bikes|stations|lyft|bay wheels)\s+(?:near|around|at|in)\s+(.+)',
        r'(?:find|search)\s+(?:bikes|stations)\s+(?:near|around|at|in)\s+(.+)',
        r'(?:nearby|closest)\s+(?:bikes|stations)\s+(.+)',
        r'(?:near|around)\s+(.+)',
    ]
    
    import re
    for pattern in patterns:
        match = re.search(pattern, content)
        if match:
            location = match.group(1).strip()
            # Clean up common words that aren't part of location
            location = re.sub(r'\b(me|please|thanks|thank you|now)\b', '', location).strip()
            if location and len(location) > 2:
                return location
    
    # If no pattern matches, check if message contains coordinates
    coord_match = re.search(r'([-+]?\d*\.?\d+),\s*([-+]?\d*\.?\d+)', content)
    if coord_match:
        return f"{coord_match.group(1)},{coord_match.group(2)}"
    
    return None

# Graceful shutdown: close aiohttp session
async def _close_session():
    global SESSION
    if SESSION and not SESSION.closed:
        await SESSION.close()

def main():
    try:
        if not DISCORD_TOKEN:
            raise RuntimeError("DISCORD_TOKEN not set.")
        BOT.run(DISCORD_TOKEN)
    finally:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(_close_session())
            else:
                loop.run_until_complete(_close_session())
        except Exception:
            pass

if __name__ == "__main__":
    main()
