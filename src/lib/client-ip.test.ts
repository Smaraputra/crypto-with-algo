// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { clientIp, rateLimitIdentity } from './client-ip';

const headers = (init: Record<string, string>) => new Headers(init);

describe('clientIp', () => {
  it('reads the visitor address from Cloudflare when Cloudflare is the caller', () => {
    expect(
      clientIp(headers({ 'x-forwarded-for': '172.64.10.20', 'cf-connecting-ip': '203.0.113.7' }))
    ).toBe('203.0.113.7');
  });

  it('accepts a Cloudflare IPv6 edge address', () => {
    expect(
      clientIp(headers({ 'x-forwarded-for': '2606:4700::6810:1', 'cf-connecting-ip': '203.0.113.7' }))
    ).toBe('203.0.113.7');
  });

  it('ignores a forged cf-connecting-ip from a caller that is not Cloudflare', () => {
    expect(
      clientIp(headers({ 'x-forwarded-for': '198.51.100.9', 'cf-connecting-ip': '203.0.113.7' }))
    ).toBe('198.51.100.9');
  });

  it('uses the last forwarded entry, the one our own proxy wrote', () => {
    expect(clientIp(headers({ 'x-forwarded-for': '1.2.3.4, 198.51.100.9' }))).toBe('198.51.100.9');
  });

  it('falls back to the edge address when Cloudflare sends no usable visitor address', () => {
    expect(clientIp(headers({ 'x-forwarded-for': '172.64.10.20' }))).toBe('172.64.10.20');
    expect(
      clientIp(headers({ 'x-forwarded-for': '172.64.10.20', 'cf-connecting-ip': 'not-an-ip' }))
    ).toBe('172.64.10.20');
  });

  it('recognises a Cloudflare address written as mapped IPv6', () => {
    expect(
      clientIp(headers({ 'x-forwarded-for': '::ffff:172.64.10.20', 'cf-connecting-ip': '203.0.113.7' }))
    ).toBe('203.0.113.7');
  });

  it('falls back to localhost without a forwarded header', () => {
    expect(clientIp(headers({ 'cf-connecting-ip': '203.0.113.7' }))).toBe('127.0.0.1');
  });
});

describe('rateLimitIdentity', () => {
  it('keeps an IPv4 address as it is', () => {
    expect(rateLimitIdentity('203.0.113.7')).toBe('203.0.113.7');
  });

  it('counts one IPv6 /64 network as one visitor', () => {
    const a = rateLimitIdentity('2001:db8:1:2::1');
    const b = rateLimitIdentity('2001:0db8:0001:0002:ffff:ffff:ffff:ffff');
    expect(a).toBe(b);
    expect(rateLimitIdentity('2001:db8:1:3::1')).not.toBe(a);
  });

  it('treats a mapped IPv6 address as its IPv4 address', () => {
    expect(rateLimitIdentity('::ffff:203.0.113.7')).toBe('203.0.113.7');
  });

  it('counts a wider IPv6 network as one when asked to', () => {
    const a = rateLimitIdentity('2001:db8:1:2::1', 48);
    expect(rateLimitIdentity('2001:db8:1:ffff::1', 48)).toBe(a);
    expect(rateLimitIdentity('2001:db8:2:2::1', 48)).not.toBe(a);
    expect(rateLimitIdentity('203.0.113.7', 48)).toBe('203.0.113.7');
  });
});
