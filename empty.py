import asyncio
import logging
import sys
import json
import math
from datetime import datetime
from typing import Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.client.default import DefaultBotProperties
from web3 import Web3
from tronpy import Tron
from tronpy.providers import HTTPProvider
from mirror import start_swap_monitor, stop_swap_monitor, get_latest_swaps_snapshot

# --- CONFIGURATION ---
BOT_TOKEN = "8409373050:AAGmVo8OQhL-Insf7SwXclyKruI1zfoGENw"

# API and RPC
WHITEBIT_API_URL = "https://whitebit.com/api/v4/public/ticker"
TRON_API_KEY = "452d40d0-ba59-4746-aa46-cc9db6700a76"

# Chain configurations
CHAINS = {
    "ETHEREUM": {
        "rpc": "https://ethereum-rpc.publicnode.com",
        "pool_address": "0xa47caceff117ae0a889b13a920e1e9cd2279bae0",
        "wbt_address": "0x925206b8a707096ed26ae47c84747fe0bb734f59",
        "usdt_address": "0xdac17f958d2ee523a2206206994597c13d831ec7",
        "type": "EVM"
    },
    "WHITECHAIN": {
        "rpc": "https://rpc.whitechain.io",
        "pool_address": "0xB43dD795732c1023D38fEa21b2472986C0975262",
        "wbt_address": "0xb044a2a1e3C3deb17e3602bF088811d9bDc762EA",
        "usdt_address": "0xF97B9Bf62916f1EB42Dd906a7254603e7b9FC4a7",
        "type": "EVM"
    },
    "TRON": {
        "pool_address": "TUHuX6HzsRaLgc8khVyzR241JHzedKBGGG",
        "wbt_address": "TFptbWaARrWTX5Yvy3gNG5Lm8BmhPx82Bt",
        "usdt_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        "type": "TRON"
    }
}

# --- GLOBAL VARIABLES ---
monitoring_enabled = False
monitoring_users = set()
bot_instance = None
swap_alert_users = set()
swap_monitoring_enabled = False

# Swap alert baseline: per-chain last seen transaction
last_swap_tx: dict[str, Optional[str]] = {}

# --- SETUP LOGGING ---
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- ARBITRAGE CALCULATION FUNCTIONS ---

def get_amount_out(amount_in, reserve_in, reserve_out):
    """Uniswap V2 getAmountOut formula"""
    amount_in_with_fee = amount_in * 997  # 0.3% fee
    numerator = amount_in_with_fee * reserve_out
    denominator = (reserve_in * 1000) + amount_in_with_fee
    return numerator / denominator

def get_amount_in(amount_out, reserve_in, reserve_out):
    """Uniswap V2 getAmountIn formula"""
    numerator = reserve_in * amount_out * 1000
    denominator = (reserve_out - amount_out) * 997
    return (numerator / denominator) + 1

def calc_optimal_buy_dex(res_usdt, res_wbt, price_cex, fee=0.003):
    """Calculate optimal USDT amount to buy WBT on DEX"""
    gamma = 1 - fee
    try:
        term_under_sqrt = res_usdt * res_wbt * price_cex * gamma
        sqrt_val = math.sqrt(term_under_sqrt)
        numerator = sqrt_val - res_usdt
        optimal_usdt_in = numerator / gamma
        return optimal_usdt_in if optimal_usdt_in > 0 else 0
    except ValueError:
        return 0

def calc_optimal_sell_dex(res_usdt, res_wbt, price_cex, fee=0.003):
    """Calculate optimal WBT amount to sell on DEX"""
    gamma = 1 - fee
    try:
        numerator_inner = res_wbt * res_usdt * gamma
        term_under_sqrt = numerator_inner / price_cex
        sqrt_val = math.sqrt(term_under_sqrt)
        numerator = sqrt_val - res_wbt
        optimal_wbt_in = numerator / gamma
        return optimal_wbt_in if optimal_wbt_in > 0 else 0
    except ValueError:
        return 0

# --- DATA FETCHING FUNCTIONS ---

async def get_cex_price() -> Optional[float]:
    """Get WBT/USDT price from WhiteBIT"""
    try:
        async with aiohttp.ClientSession() as session:
            params = {"market": "WBT_USDT"}
            async with session.get(WHITEBIT_API_URL, params=params, timeout=5) as response:
                data = await response.json()
                
                # Handle different API response formats
                if 'result' in data:
                    if isinstance(data['result'], list):
                        price = data['result'][0].get('price') or data['result'][0].get('last')
                    else:
                        price = data['result'].get('last_price')
                else:
                    price = data.get('result', {}).get('last_price')
                
                if not price and 'WBT_USDT' in data:
                    price = data['WBT_USDT'].get('last_price')
                
                return float(price) if price else None
    except Exception as e:
        logger.error(f"[CEX Error] Failed to get WhiteBIT price: {e}")
        return None

async def get_evm_reserves(chain_config) -> Tuple[Optional[float], Optional[float]]:
    """Get reserves from Ethereum or Whitechain"""
    try:
        w3 = Web3(Web3.HTTPProvider(chain_config['rpc']))
        if not w3.is_connected():
            return None, None

        pool_addr = Web3.to_checksum_address(chain_config['pool_address'])
        wbt_addr = Web3.to_checksum_address(chain_config['wbt_address'])
        usdt_addr = Web3.to_checksum_address(chain_config['usdt_address'])

        # ABI
        pool_abi = json.loads('[{"constant":true,"inputs":[],"name":"getReserves","outputs":[{"internalType":"uint112","name":"_reserve0","type":"uint112"},{"internalType":"uint112","name":"_reserve1","type":"uint112"},{"internalType":"uint32","name":"_blockTimestampLast","type":"uint32"}],"payable":false,"stateMutability":"view","type":"function"}, {"constant":true,"inputs":[],"name":"token0","outputs":[{"internalType":"address","name":"","type":"address"}],"payable":false,"stateMutability":"view","type":"function"}]')
        token_abi = json.loads('[{"constant":true,"inputs":[],"name":"decimals","outputs":[{"name":"","type":"uint8"}],"payable":false,"stateMutability":"view","type":"function"}]')

        pool_contract = w3.eth.contract(address=pool_addr, abi=pool_abi)
        wbt_contract = w3.eth.contract(address=wbt_addr, abi=token_abi)
        usdt_contract = w3.eth.contract(address=usdt_addr, abi=token_abi)

        # Get data
        reserves = pool_contract.functions.getReserves().call()
        token0 = pool_contract.functions.token0().call()
        wbt_decimals = wbt_contract.functions.decimals().call()
        usdt_decimals = usdt_contract.functions.decimals().call()

        # Normalize (Wei -> Ether/Float)
        r0 = reserves[0]
        r1 = reserves[1]

        if token0.lower() == wbt_addr.lower():
            wbt_res_raw, usdt_res_raw = r0, r1
        else:
            wbt_res_raw, usdt_res_raw = r1, r0

        wbt_res = wbt_res_raw / (10 ** wbt_decimals)
        usdt_res = usdt_res_raw / (10 ** usdt_decimals)

        return wbt_res, usdt_res

    except Exception as e:
        logger.error(f"[{chain_config['type']} Error] {e}")
        return None, None

async def get_tron_reserves(chain_config) -> Tuple[Optional[float], Optional[float]]:
    """Get reserves from Tron"""
    try:
        provider = HTTPProvider(api_key=TRON_API_KEY)
        client = Tron(provider)

        pool_addr = chain_config['pool_address']
        wbt_contract_addr = chain_config['wbt_address']
        usdt_contract_addr = chain_config['usdt_address']

        # Get WBT contract
        cntr_wbt = client.get_contract(wbt_contract_addr)
        dec_wbt = cntr_wbt.functions.decimals()
        bal_wbt = cntr_wbt.functions.balanceOf(pool_addr) / (10 ** dec_wbt)

        # Get USDT contract
        cntr_usdt = client.get_contract(usdt_contract_addr)
        dec_usdt = cntr_usdt.functions.decimals()
        bal_usdt = cntr_usdt.functions.balanceOf(pool_addr) / (10 ** dec_usdt)

        return bal_wbt, bal_usdt

    except Exception as e:
        logger.error(f"[TRON Error] {e}")
        return None, None

async def get_dex_price_for_amount(chain_name: str, amount_wbt: float) -> Optional[float]:
    """Get USDT received for selling amount_wbt WBT on DEX"""
    try:
        config = CHAINS[chain_name.upper()]
        
        if config['type'] == 'EVM':
            wbt_res, usdt_res = await get_evm_reserves(config)
        else:
            wbt_res, usdt_res = await get_tron_reserves(config)
            
        if wbt_res is None or usdt_res is None or wbt_res == 0:
            return None
            
        # Simulate selling amount_wbt WBT
        amount_in_with_fee = amount_wbt * 0.997
        usdt_out = (amount_in_with_fee * usdt_res) / (wbt_res + amount_in_with_fee)
        return usdt_out
        
    except Exception as e:
        logger.error(f"Error getting DEX price for {chain_name}: {e}")
        return None

# --- MAX PROFIT CALCULATION ---

async def calculate_max_profit():
    """Calculate optimal arbitrage opportunities"""
    result_lines = ["🔍 **ARBITRAGE SCANNER RESULTS**"]
    
    # 1. Get CEX price
    cex_price = await get_cex_price()
    if not cex_price:
        return "❌ Failed to get WhiteBIT price"
    
    result_lines.append(f"💰 **WhiteBIT Price**: ${cex_price:.4f}")
    result_lines.append("─" * 40)
    
    best_profit = 0
    best_opportunity = None
    
    for chain_name, config in CHAINS.items():
        result_lines.append(f"📡 **{chain_name}**")
        
        # Get reserves
        if config['type'] == 'EVM':
            wbt_res, usdt_res = await get_evm_reserves(config)
        else:
            wbt_res, usdt_res = await get_tron_reserves(config)
            
        if wbt_res is None or usdt_res is None or wbt_res == 0:
            result_lines.append("   ⚠️ No liquidity")
            continue
            
        # Calculate DEX price
        dex_price = usdt_res / wbt_res
        price_diff = ((dex_price - cex_price) / cex_price) * 100
        
        result_lines.append(f"   📊 DEX Price: ${dex_price:.4f} ({price_diff:+.2f}%)")
        
        # Check both scenarios
        # Scenario A: Buy on DEX, Sell on CEX
        if dex_price < cex_price:
            opt_usdt_in = calc_optimal_buy_dex(usdt_res, wbt_res, cex_price)
            if opt_usdt_in > 10:
                amount_in_with_fee = opt_usdt_in * 0.997
                wbt_out = (amount_in_with_fee * wbt_res) / (usdt_res + amount_in_with_fee)
                revenue = wbt_out * cex_price
                profit = revenue - opt_usdt_in
                
                if profit > best_profit:
                    best_profit = profit
                    best_opportunity = f"🟢 **{chain_name}**: Buy DEX → Sell CEX\n" \
                                     f"   Invest: ${opt_usdt_in:.2f} USDT\n" \
                                     f"   Profit: ${profit:.2f}"     
                result_lines.append(f"   🟢 Buy DEX → Sell CEX")
                result_lines.append(f"      Optimal: ${opt_usdt_in:.2f} USDT->Profit: ${profit:.2f}")
        
        # Scenario B: Buy on CEX, Sell on DEX
        elif dex_price > cex_price:
            opt_wbt_in = calc_optimal_sell_dex(usdt_res, wbt_res, cex_price)
            if opt_wbt_in > 1:
                cost_on_cex = opt_wbt_in * cex_price
                amount_in_with_fee = opt_wbt_in * 0.997
                usdt_out = (amount_in_with_fee * usdt_res) / (wbt_res + amount_in_with_fee)
                profit = usdt_out - cost_on_cex  
                if profit > best_profit:
                    best_profit = profit
                    best_opportunity = f"🟢 **{chain_name}**: Buy CEX → Sell DEX\n" \
                                     f"   Buy: {opt_wbt_in:.2f} WBT (${cost_on_cex:.2f})\n" \
                                     f"   Profit: ${profit:.2f}"     
                result_lines.append(f"   🟢 Buy CEX → Sell DEX")
                result_lines.append(f"      Optimal: {opt_wbt_in:.2f} WBT->Profit: ${profit:.2f}")
        result_lines.append("")
    if best_opportunity:
        result_lines.append("🎯 **BEST OPPORTUNITY**")
        result_lines.append(best_opportunity)
    else:
        result_lines.append("😴 No profitable opportunities found")
    
    return "\n".join(result_lines)

# --- BUY PRICE CALCULATION ---

async def calculate_buy_prices():
    cex_price = await get_cex_price()
    if not cex_price:
        return
    """Calculate required WhiteBIT buy prices for target profits"""
    result_lines = ["💰 **BUY PRICE CALCULATOR**"]
    result_lines.append("Calculate required WhiteBIT buy price for target profit")
    result_lines.append(f"Wbtprice: ${cex_price:.4f}")
    result_lines.append("─" * 40)
    
    # Target profits
    targets = {
        "ETHEREUM": {"wbt_amount": 50, "target_profit": 20},
        "TRON": {"wbt_amount": 50, "target_profit": 27},
        "WHITECHAIN": {"wbt_amount": 30, "target_profit": 10}
    }
  
    for chain_name, params in targets.items():
        wbt_amount = params["wbt_amount"]
        target_profit = params["target_profit"]
        
        # Get USDT received from selling on DEX
        usdt_received = await get_dex_price_for_amount(chain_name, wbt_amount)
        
        if usdt_received:
            # Formula: profit = usdt_received - (wbt_amount * whitebit_price)
            # So: whitebit_price = (usdt_received - target_profit) / wbt_amount
            required_whitebit_price = (usdt_received - target_profit) / wbt_amount
            
            result_lines.append(f"📊 **{chain_name}**")
            result_lines.append(f"   Sell {wbt_amount} WBT on DEX: ${usdt_received:.2f}")
            result_lines.append(f"   Target profit: ${target_profit:.2f}")
            result_lines.append(f"   → Buy on WhiteBIT at: **${required_whitebit_price:.4f}** per WBT")
            result_lines.append("")
        else:
            result_lines.append(f"❌ {chain_name}: Failed to get DEX data")
            result_lines.append("")
    
    return "\n".join(result_lines)

# --- MONITORING SYSTEM ---

async def check_monitoring():
    """Check for profit opportunities and send notifications"""
    if not monitoring_users or not bot_instance:
        return
    
    # Get current WhiteBIT price
    cex_price = await get_cex_price()
    if not cex_price:
        return
    
    profitable_chains = []
    
    for chain_name, config in CHAINS.items():
        # Get reserves
        if config['type'] == 'EVM':
            wbt_res, usdt_res = await get_evm_reserves(config)
        else:
            wbt_res, usdt_res = await get_tron_reserves(config)
            
        if wbt_res is None or usdt_res is None or wbt_res == 0:
            continue
        
        # Calculate DEX price
        dex_price = usdt_res / wbt_res
        
        # Set profit thresholds
        if chain_name == "ETHEREUM":
            threshold = 20
        elif chain_name == "TRON":
            threshold = 25
        elif chain_name == "WHITECHAIN":
            threshold = 10
        else:
            continue
        
        # Calculate optimal profit
        profit = 0
        if dex_price < cex_price:
            # Buy on DEX, Sell on CEX
            opt_usdt_in = calc_optimal_buy_dex(usdt_res, wbt_res, cex_price)
            if opt_usdt_in > 10:
                amount_in_with_fee = opt_usdt_in * 0.997
                wbt_out = (amount_in_with_fee * wbt_res) / (usdt_res + amount_in_with_fee)
                revenue = wbt_out * cex_price
                profit = revenue - opt_usdt_in
        elif dex_price > cex_price:
            # Buy on CEX, Sell on DEX
            opt_wbt_in = calc_optimal_sell_dex(usdt_res, wbt_res, cex_price)
            if opt_wbt_in > 1:
                cost_on_cex = opt_wbt_in * cex_price
                amount_in_with_fee = opt_wbt_in * 0.997
                usdt_out = (amount_in_with_fee * usdt_res) / (wbt_res + amount_in_with_fee)
                profit = usdt_out - cost_on_cex
        
        # Check if profit exceeds threshold
        if profit >= threshold:
            profitable_chains.append((chain_name, profit))
    
    # Send notifications if profitable opportunities found
    if profitable_chains:
        timestamp = datetime.now().strftime("%H:%M:%S")
        message_lines = [f"🚨 **PROFIT ALERT** ({timestamp})"]
        
        for chain_name, profit in profitable_chains:
            if chain_name == "ETHEREUM":
                threshold = 20
            elif chain_name == "TRON":
                threshold = 25
            elif chain_name == "WHITECHAIN":
                threshold = 10
            else:
                threshold = 0
            
            message_lines.append(f"✅WBTPRICE:{cex_price}  **{chain_name}**: ${profit:.2f} profit (Threshold: ${threshold})")
        
        message_lines.append("")
        message_lines.append("Use /maxprofit for details")
        message = "\n".join(message_lines)
        
        # Send to all monitoring users
        for user_id in list(monitoring_users):
            try:
                await bot_instance.send_message(user_id, message)
            except Exception as e:
                logger.error(f"Failed to send notification to {user_id}: {e}")
                monitoring_users.discard(user_id)

# --- TELEGRAM BOT ---

# Create router
router = Router()

# Create keyboard
keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Max profit")],
        [KeyboardButton(text="Monitor")],
        [KeyboardButton(text="Buy price")],
        [KeyboardButton(text="Swap alert")]
    ],
    resize_keyboard=True
)

@router.message(Command("start"))
async def cmd_start(message: Message):
    """Start command handler"""
    welcome_text = (
        "🤖 **WBT Arbitrage Bot**\n\n"
        "Available commands:\n"
        "• **Max profit** - Find optimal arbitrage opportunities\n"
        "• **Monitor** - Enable/disable profit monitoring\n"
        "• **Buy price** - Calculate required buy prices for target profits\n\n"
        "Monitoring thresholds:\n"
        "• Ethereum: $20 profit\n"
        "• Tron: $25 profit\n"
        "• Whitechain: $10 profit"
    )
    await message.answer(welcome_text, reply_markup=keyboard)

@router.message(F.text == "Max profit")
async def cmd_max_profit(message: Message):
    """Max profit button handler"""
    processing_msg = await message.answer("🔍 Scanning for opportunities...")
    
    try:
        result = await calculate_max_profit()
        await processing_msg.delete()
        await message.answer(result, parse_mode="Markdown")
    except Exception as e:
        await processing_msg.delete()
        await message.answer(f"❌ Error: {str(e)}")

@router.message(F.text == "Buy price")
async def cmd_buy_price(message: Message):
    """Buy price button handler"""
    processing_msg = await message.answer("💰 Calculating buy prices...")
    
    try:
        result = await calculate_buy_prices()
        await processing_msg.delete()
        await message.answer(result, parse_mode="Markdown")
    except Exception as e:
        await processing_msg.delete()
        await message.answer(f"❌ Error: {str(e)}")

@router.message(F.text == "Monitor")
async def cmd_monitor(message: Message):
    """Monitor button handler"""
    global monitoring_enabled
    
    user_id = message.from_user.id
    
    if user_id in monitoring_users:
        monitoring_users.remove(user_id)
        status = "❌ Monitoring stopped"
    else:
        monitoring_users.add(user_id)
        status = "✅ Monitoring started"
        
        # Ensure monitoring task is running
        if not monitoring_enabled:
            monitoring_enabled = True
            asyncio.create_task(monitoring_task())
    
    status_text = (
        f"{status}\n\n"
        "You will receive notifications when:\n"
        "• Ethereum profit ≥ $20\n"
        "• Tron profit ≥ $25\n"
        "• Whitechain profit ≥ $10\n\n"
        "Click Monitor again to stop."
    )
    
    await message.answer(status_text)

@router.message(F.text == "Swap alert")
async def cmd_swap_alert(message: Message):
    global swap_monitoring_enabled
    user_id = message.from_user.id
    if user_id in swap_alert_users:
        swap_alert_users.remove(user_id)
        status = "❌ Swap alerts stopped"
        if not swap_alert_users and swap_monitoring_enabled:
            stop_swap_monitor()
            swap_monitoring_enabled = False
    else:
        swap_alert_users.add(user_id)
        status = "✅ Swap alerts started"
        if not swap_monitoring_enabled:
            swap_monitoring_enabled = True
            # Initialize baseline latest swap per chain
            global last_swap_tx
            try:
                snapshot = await asyncio.to_thread(get_latest_swaps_snapshot)
                last_swap_tx = {name: snapshot.get(name) for name in snapshot}
            except Exception as e:
                logger.error(f"Failed to snapshot latest swaps: {e}")
                last_swap_tx = {}
            async def on_swap(chain_name, pool_address, tx_hash):
                prev = last_swap_tx.get(chain_name)
                if prev == tx_hash:
                    return
                last_swap_tx[chain_name] = tx_hash
                if not swap_alert_users:
                    return
                timestamp = datetime.now().strftime("%H:%M:%S")
                text = f"🚨 Swap detected ({timestamp})\nChain: {chain_name}\nPool: {pool_address}\nTx: {tx_hash}"
                for uid in list(swap_alert_users):
                    try:
                        await bot_instance.send_message(uid, text)
                    except Exception as e:
                        logger.error(f"Failed to send swap alert to {uid}: {e}")
                        swap_alert_users.discard(uid)
            start_swap_monitor(on_swap)
    await message.answer(status)

async def monitoring_task():
    """Background monitoring task"""
    global monitoring_enabled
    
    while monitoring_enabled or monitoring_users:
        if monitoring_users:
            await check_monitoring()
        
        # Wait 60 seconds before next check
        await asyncio.sleep(60)
        
        # Stop if no users and monitoring disabled
        if not monitoring_users and not monitoring_enabled:
            break

# --- MAIN FUNCTION ---

async def main():
    """Main function to start the bot"""
    global bot_instance
    
    # Initialize bot
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="Markdown"))
    bot_instance = bot
    dp = Dispatcher()
    dp.include_router(router)
    
    logger.info("Bot is starting...")
    
    # Start monitoring task in background
    asyncio.create_task(monitoring_task())
    
    # Start polling
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped")
    except Exception as e:
        logger.error(f"Fatal error: {e}")