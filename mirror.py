import time
import requests
from web3 import Web3
import asyncio

# Configuration
TRON_API_KEY = "452d40d0-ba59-4746-aa46-cc9db6700a76"

CHAINS = {
    "ETHEREUM": {
        "rpc": "https://ethereum-rpc.publicnode.com",
        "pool_address": "0xa47caceff117ae0a889b13a920e1e9cd2279bae0",
        "type": "EVM"
    },
    "WHITECHAIN": {
        "rpc": "https://rpc.whitechain.io",
        "pool_address": "0xB43dD795732c1023D38fEa21b2472986C0975262",
        "type": "EVM"
    },
    "TRON": {
        "pool_address": "TUHuX6HzsRaLgc8khVyzR241JHzedKBGGG",
        "type": "TRON"
    }
}

# The standard Topic0 for Swap events (Uniswap V2 / SunSwap / WhiteSwap)
SWAP_EVENT_TOPIC = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"

def get_evm_swaps(chain_name, config, last_block):
    w3 = Web3(Web3.HTTPProvider(config['rpc']))
    try:
        current_block = w3.eth.block_number
        
        # On first run, start from the current block (no history backfill)
        if last_block == 0:
            start_block = current_block
        else:
            start_block = last_block + 1

        if start_block > current_block:
            return current_block, []

        print(f"   [Checking {chain_name}] Blocks {start_block} to {current_block}...")
        
        logs = w3.eth.get_logs({
            "fromBlock": start_block,
            "toBlock": current_block,
            "address": Web3.to_checksum_address(config['pool_address']),
            "topics": [SWAP_EVENT_TOPIC]
        })
        return current_block, logs
    except Exception as e:
        print(f"   [Error {chain_name}]: {e}")
        return last_block, []

def get_tron_swaps(pool_address, last_timestamp):
    # Start from now on first run (avoid backfill)
    if last_timestamp == 0:
        last_timestamp = int(time.time() * 1000)

    url = f"https://api.trongrid.io/v1/contracts/{pool_address}/events"
    headers = {"TRON-PRO-API-KEY": TRON_API_KEY}
    params = {
        "event_name": "Swap",
        "only_confirmed": "true",
        "order_by": "timestamp,desc",
        "min_timestamp": last_timestamp + 1
    }
    
    try:
        print(f"   [Checking TRON] since timestamp {last_timestamp}...")
        response = requests.get(url, headers=headers, params=params)
        data = response.json()
        if data.get('success'):
            return data.get('data', [])
        return []
    except Exception as e:
        print(f"   [Error TRON]: {e}")
        return []

def get_latest_evm_swap_tx(chain_name, config):
    try:
        w3 = Web3(Web3.HTTPProvider(config['rpc']))
        current_block = w3.eth.block_number
        logs = w3.eth.get_logs({
            "fromBlock": current_block,
            "toBlock": current_block,
            "address": Web3.to_checksum_address(config['pool_address']),
            "topics": [SWAP_EVENT_TOPIC]
        })
        if logs:
            return logs[-1]['transactionHash'].hex()
        return None
    except Exception as e:
        print(f"   [Error latest {chain_name}]: {e}")
        return None

def get_latest_tron_swap_tx(pool_address):
    url = f"https://api.trongrid.io/v1/contracts/{pool_address}/events"
    headers = {"TRON-PRO-API-KEY": TRON_API_KEY}
    params = {
        "event_name": "Swap",
        "only_confirmed": "true",
        "order_by": "timestamp,desc",
        "limit": 1
    }
    try:
        response = requests.get(url, headers=headers, params=params)
        data = response.json()
        if data.get('success') and data.get('data'):
            return data['data'][0].get('transaction_id')
        return None
    except Exception as e:
        print(f"   [Error latest TRON]: {e}")
        return None

def get_latest_swaps_snapshot():
    snapshot = {}
    for name, config in CHAINS.items():
        if config['type'] == "EVM":
            snapshot[name] = get_latest_evm_swap_tx(name, config)
        elif config['type'] == "TRON":
            snapshot[name] = get_latest_tron_swap_tx(config['pool_address'])
        else:
            snapshot[name] = None
    return snapshot

# --- Async Swap Monitor API ---
_swap_monitor_task = None
_swap_monitor_running = False

async def _swap_monitor_loop(callback):
    print("--- 🔎 ASYNC SWAP MONITOR STARTED ---")
    last_blocks = {name: 0 for name in CHAINS if CHAINS[name]['type'] == "EVM"}
    last_tron_ts = int(time.time() * 1000)
    while _swap_monitor_running:
        for name, config in CHAINS.items():
            if config['type'] == "EVM":
                new_block, events = await asyncio.to_thread(get_evm_swaps, name, config, last_blocks[name])
                for event in events:
                    tx_hash = event['transactionHash'].hex()
                    try:
                        if asyncio.iscoroutinefunction(callback):
                            await callback(name, config['pool_address'], tx_hash)
                        else:
                            await asyncio.to_thread(callback, name, config['pool_address'], tx_hash)
                    except Exception as e:
                        print(f"[Callback error] {e}")
                last_blocks[name] = new_block
            elif config['type'] == "TRON":
                events = await asyncio.to_thread(get_tron_swaps, config['pool_address'], last_tron_ts)
                for event in events:
                    tx_hash = event.get('transaction_id')
                    try:
                        if asyncio.iscoroutinefunction(callback):
                            await callback(name, config['pool_address'], tx_hash)
                        else:
                            await asyncio.to_thread(callback, name, config['pool_address'], tx_hash)
                    except Exception as e:
                        print(f"[Callback error] {e}")
                    if event.get('block_timestamp', 0) > last_tron_ts:
                        last_tron_ts = event['block_timestamp']
                if last_tron_ts == 0:
                    last_tron_ts = int(time.time() * 1000)
        await asyncio.sleep(15)
    print("--- ⛔ ASYNC SWAP MONITOR STOPPED ---")

def start_swap_monitor(callback):
    global _swap_monitor_task, _swap_monitor_running
    if _swap_monitor_task is not None and not _swap_monitor_task.done():
        return False
    _swap_monitor_running = True
    _swap_monitor_task = asyncio.create_task(_swap_monitor_loop(callback))
    return True

def stop_swap_monitor():
    global _swap_monitor_task, _swap_monitor_running
    _swap_monitor_running = False
    return True

# Standalone runner remains unchanged

def main():
    print("--- 🔎 POOL MONITOR STARTED ---")
    
    # Track the last seen block/timestamp for each chain
    last_blocks = {name: 0 for name in CHAINS if CHAINS[name]['type'] == "EVM"}
    last_tron_ts = 0

    while True:
        for name, config in CHAINS.items():
            if config['type'] == "EVM":
                new_block, events = get_evm_swaps(name, config, last_blocks[name])
                for event in events:
                    print(f"\n🚨 [SWAP DETECTED - {name}]")
                    print(f"   Pool: {config['pool_address']}")
                    print(f"   Tx Hash: {event['transactionHash'].hex()}")
                    print("-" * 30)
                last_blocks[name] = new_block

            elif config['type'] == "TRON":
                events = get_tron_swaps(config['pool_address'], last_tron_ts)
                for event in events:
                    print(f"\n🚨 [SWAP DETECTED - TRON]")
                    print(f"   Pool: {config['pool_address']}")
                    print(f"   Tx Hash: {event['transaction_id']}")
                    print("-" * 30)
                    # Update timestamp to the newest event
                    if event['block_timestamp'] > last_tron_ts:
                        last_tron_ts = event['block_timestamp']
                
                # If no events found yet, set the timestamp to now so we don't keep checking history
                if last_tron_ts == 0:
                    last_tron_ts = int(time.time() * 1000)

        print("...waiting 15s for next scan...")
        time.sleep(15)

if __name__ == "__main__":
    main()