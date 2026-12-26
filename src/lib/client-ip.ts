import { BlockList, isIP } from 'node:net';

/**
 * Cloudflare's published edge ranges (https://www.cloudflare.com/ips-v4 and
 * /ips-v6, read 2026-12-26). A range missing here is safe: its visitors are
 * then counted together under the edge address.
 */
const CLOUDFLARE_IPV4 = [
  '173.245.48.0/20',
  '103.21.244.0/22',
  '103.22.200.0/22',
  '103.31.4.0/22',
  '141.101.64.0/18',
  '108.162.192.0/18',
  '190.93.240.0/20',
  '188.114.96.0/20',
  '197.234.240.0/22',
  '198.41.128.0/17',
  '162.158.0.0/15',
  '104.16.0.0/13',
  '104.24.0.0/14',
  '172.64.0.0/13',
  '131.0.72.0/22',
];
const CLOUDFLARE_IPV6 = [
  '2400:cb00::/32',
  '2606:4700::/32',
  '2803:f800::/32',
  '2405:b500::/32',
  '2405:8100::/32',
  '2a06:98c0::/29',
  '2c0f:f248::/32',
];

const cloudflare = new BlockList();
for (const [ranges, family] of [
  [CLOUDFLARE_IPV4, 'ipv4'],
  [CLOUDFLARE_IPV6, 'ipv6'],
] as const) {
  for (const range of ranges) {
    const [network, prefix] = range.split('/');
    cloudflare.addSubnet(network, Number(prefix), family);
  }
}

/** The eight 16-bit groups of a valid IPv6 address. */
function ipv6Groups(ip: string): number[] {
  // The URL parser writes every form (mixed case, embedded IPv4) as plain hex.
  const canonical = new URL(`http://[${ip.split('%')[0]}]`).hostname.slice(1, -1);
  const [head, tail] = canonical.split('::');
  const left = head ? head.split(':') : [];
  const right = tail ? tail.split(':') : [];
  const zeros = Array<string>(8 - left.length - right.length).fill('0');
  return [...left, ...zeros, ...right].map((group) => parseInt(group, 16));
}

/** An IPv4 address written as IPv6 (::ffff:1.2.3.4) becomes the IPv4 address. */
function unmap(ip: string): string {
  if (isIP(ip) !== 6) return ip;
  const groups = ipv6Groups(ip);
  if (groups.slice(0, 5).some((g) => g !== 0) || groups[5] !== 0xffff) return ip;
  return [groups[6] >> 8, groups[6] & 0xff, groups[7] >> 8, groups[7] & 0xff].join('.');
}

function isCloudflare(ip: string): boolean {
  const version = isIP(ip);
  return version !== 0 && cloudflare.check(ip, version === 6 ? 'ipv6' : 'ipv4');
}

/**
 * The visitor's address.
 *
 * The last `x-forwarded-for` entry is the one our own proxy wrote: the address
 * that connected to it. Behind Cloudflare that is a shared edge address, so the
 * visitor is read from `cf-connecting-ip`, and only then, because anyone can
 * send that header to the server directly.
 *
 * Cloudflare overwrites the header for visitors of our domain. A Cloudflare
 * Worker can choose it when it calls the server under another host name, which
 * our proxy does not serve. So this is good enough to count requests by, and is
 * no proof of identity: nothing may grant access by address.
 */
export function clientIp(headers: Headers): string {
  const forwarded = headers.get('x-forwarded-for')?.split(',').at(-1)?.trim();
  if (!forwarded) return '127.0.0.1';

  const peer = unmap(forwarded);
  if (isCloudflare(peer)) {
    const visitor = headers.get('cf-connecting-ip')?.trim();
    if (visitor && isIP(visitor) !== 0) return unmap(visitor);
  }
  return peer;
}

/**
 * What a rate limit counts for an address. One IPv6 visitor usually holds a
 * whole /64 network, so all its addresses count as one. A site gets up to a /48,
 * for limits that must hold against somebody who uses all of it.
 */
export function rateLimitIdentity(ip: string, ipv6Prefix: 48 | 64 = 64): string {
  const address = unmap(ip);
  if (isIP(address) !== 6) return address;
  const network = ipv6Groups(address).slice(0, ipv6Prefix / 16);
  return `${network.map((group) => group.toString(16)).join(':')}::/${ipv6Prefix}`;
}
