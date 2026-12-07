"""Atomic Redis Lua scripts for dual RPM/TPM token-bucket reserve and reconcile."""

RESERVE_LUA = """
local tb_key = KEYS[1]
local rpm_key = KEYS[2]

local tpm_limit = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local rpm_limit = tonumber(ARGV[3])
local est_tokens = tonumber(ARGV[4])

local t = redis.call('TIME')
local now_sec = tonumber(t[1])
local now_ms = now_sec * 1000 + math.floor(tonumber(t[2]) / 1000)

local tpm_rate = tpm_limit / 60000.0
local rpm_rate = rpm_limit / 60000.0

local tb_vals = redis.call('HMGET', tb_key, 'tokens', 'last_refill_ms')
local tpm_tokens = tonumber(tb_vals[1])
local tb_last = tonumber(tb_vals[2])
if tpm_tokens == nil or tb_last == nil then
    tpm_tokens = burst
    tb_last = now_ms
else
    local elapsed = math.max(0, now_ms - tb_last)
    tpm_tokens = math.min(burst, tpm_tokens + (elapsed * tpm_rate))
end

local rpm_vals = redis.call('HMGET', rpm_key, 'tokens', 'last_refill_ms')
local rpm_tokens = tonumber(rpm_vals[1])
local rpm_last = tonumber(rpm_vals[2])
if rpm_tokens == nil or rpm_last == nil then
    rpm_tokens = rpm_limit
    rpm_last = now_ms
else
    local elapsed = math.max(0, now_ms - rpm_last)
    rpm_tokens = math.min(rpm_limit, rpm_tokens + (elapsed * rpm_rate))
end

local tpm_per_sec = tpm_limit / 60.0
local reset_sec = now_sec + math.ceil(math.max(0, burst - math.max(0, tpm_tokens)) / tpm_per_sec)

if rpm_tokens < 1.0 then
    local retry_after = math.max(1, math.ceil((1.0 - rpm_tokens) / rpm_rate / 1000.0))
    return {0, math.floor(math.max(0, tpm_tokens)), retry_after, reset_sec, 'rpm'}
end

if tpm_tokens < est_tokens then
    local retry_after = math.max(1, math.ceil((est_tokens - tpm_tokens) / tpm_rate / 1000.0))
    return {0, math.floor(math.max(0, tpm_tokens)), retry_after, reset_sec, 'tpm'}
end

rpm_tokens = rpm_tokens - 1.0
tpm_tokens = tpm_tokens - est_tokens

redis.call('HSET', tb_key, 'tokens', tostring(tpm_tokens), 'last_refill_ms', tostring(now_ms))
redis.call('EXPIRE', tb_key, 120)

redis.call('HSET', rpm_key, 'tokens', tostring(rpm_tokens), 'last_refill_ms', tostring(now_ms))
redis.call('EXPIRE', rpm_key, 120)

local post_reset = now_sec + math.ceil(math.max(0, burst - math.max(0, tpm_tokens)) / tpm_per_sec)
return {1, math.floor(math.max(0, tpm_tokens)), 0, post_reset, ''}
"""

RECONCILE_LUA = """
local tb_key = KEYS[1]

local tpm_limit = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local est_tokens = tonumber(ARGV[3])
local actual_tokens = tonumber(ARGV[4])

local t = redis.call('TIME')
local now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local tpm_rate = tpm_limit / 60000.0

local tb_vals = redis.call('HMGET', tb_key, 'tokens', 'last_refill_ms')
local tpm_tokens = tonumber(tb_vals[1])
local tb_last = tonumber(tb_vals[2])
if tpm_tokens == nil or tb_last == nil then
    tpm_tokens = burst
else
    local elapsed = math.max(0, now_ms - tb_last)
    tpm_tokens = math.min(burst, tpm_tokens + (elapsed * tpm_rate))
end

local delta = est_tokens - actual_tokens
local updated = math.min(burst, tpm_tokens + delta)

redis.call('HSET', tb_key, 'tokens', tostring(updated), 'last_refill_ms', tostring(now_ms))
redis.call('EXPIRE', tb_key, 120)

return math.floor(math.max(0, updated))
"""
