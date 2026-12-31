import NextAuth, { CredentialsSignin } from 'next-auth';
import Credentials from 'next-auth/providers/credentials';
import Google from 'next-auth/providers/google';
import GitHub from 'next-auth/providers/github';
import { MongoDBAdapter } from '@auth/mongodb-adapter';
import bcrypt from 'bcryptjs';
import { z } from 'zod';
import { connectDB } from './mongodb';
import { User } from './models/user';
import { registrationOpen } from './registration';
import { MongoClient } from 'mongodb';

export class EmailNotVerifiedError extends CredentialsSignin {
  code = 'email_not_verified';
}

export const loginSchema = z.object({
  email: z.email(),
  password: z.string().min(6),
});

let adapterClient: MongoClient | null = null;

async function getMongoClient(): Promise<MongoClient> {
  if (adapterClient) return adapterClient;
  const uri = process.env.MONGODB_URI || 'mongodb://localhost:27017/cryptowithalgo';
  adapterClient = new MongoClient(uri);
  await adapterClient.connect();
  return adapterClient;
}

export async function authorizeCredentials(
  credentials: unknown
): Promise<{ id: string; name: string; email: string; image?: string } | null> {
  const parsed = loginSchema.safeParse(credentials);
  if (!parsed.success) return null;

  await connectDB();
  const user = await User.findOne({ email: parsed.data.email });
  if (!user?.password) return null;

  const passwordMatch = await bcrypt.compare(
    parsed.data.password,
    user.password
  );
  if (!passwordMatch) return null;

  if (!user.emailVerified) {
    throw new EmailNotVerifiedError();
  }

  return {
    id: user._id.toString(),
    name: user.name,
    email: user.email,
    image: user.image,
  };
}

const GITHUB_EMAILS_URL = 'https://api.github.com/user/emails';

/**
 * Whether the OAuth provider itself verified the email this sign-in presents.
 * The admin is the session whose email equals ADMIN_EMAIL, so an OAuth email
 * the provider never verified must not sign in: otherwise the first OAuth
 * identity that merely claims ADMIN_EMAIL could become the admin. Google puts
 * `email_verified` in its profile. Auth.js's GitHub provider takes the public
 * email, or else the primary (or first) entry of /user/emails without looking
 * at `verified`, so GitHub is asked with the sign-in's own token whether that
 * exact address is verified (5 s timeout). Any other provider, a missing email
 * or a failed check is a refusal.
 */
export async function oauthEmailVerified(
  provider: string,
  email: string | null | undefined,
  profile: Record<string, unknown> | undefined,
  accessToken: string | undefined,
  fetchImpl: typeof fetch = fetch
): Promise<boolean> {
  if (!email) return false;
  if (provider === 'google') {
    // For a returning identity `email` is the address stored at the first
    // sign-in, which becomes the session email, so Google's verified address
    // must be that same address, not merely some verified one.
    const googleEmail = profile?.email;
    return (
      profile?.email_verified === true &&
      typeof googleEmail === 'string' &&
      googleEmail.toLowerCase() === email.toLowerCase()
    );
  }
  if (provider === 'github') {
    if (!accessToken) return false;
    try {
      const res = await fetchImpl(GITHUB_EMAILS_URL, {
        headers: {
          Authorization: `Bearer ${accessToken}`,
          Accept: 'application/vnd.github+json',
          'User-Agent': 'cryptowithalgo',
        },
        signal: AbortSignal.timeout(5000),
      });
      if (!res.ok) return false;
      const emails: unknown = await res.json();
      if (!Array.isArray(emails)) return false;
      const wanted = email.toLowerCase();
      return emails.some(
        (e) =>
          typeof e === 'object' &&
          e !== null &&
          typeof (e as { email?: unknown }).email === 'string' &&
          (e as { email: string }).email.toLowerCase() === wanted &&
          (e as { verified?: unknown }).verified === true
      );
    } catch (err) {
      console.error('GitHub email verification check failed:', err);
      return false;
    }
  }
  return false;
}

/**
 * Whether an OAuth sign-in may go on: always for an existing account, and for
 * a new one only while registration is open. A failed lookup is a refusal.
 */
async function oauthAccountAllowed(email: string): Promise<boolean> {
  if (registrationOpen()) return true;
  try {
    await connectDB();
    return (await User.exists({ email })) !== null;
  } catch (err) {
    console.error('OAuth account lookup failed:', err);
    return false;
  }
}

/**
 * What Auth.js keeps of the provider's token answer when it links an OAuth
 * identity to a user: nothing. By default it stores the access, refresh and ID
 * token with their scope and expiry, which nothing here ever reads again. The
 * link itself (provider, the id there, our user id) is added by Auth.js. The
 * signIn callback runs before this and still gets the fresh token.
 */
const keepNoTokens = () => ({});

export const { handlers, auth, signIn, signOut } = NextAuth({
  trustHost: true,
  adapter: MongoDBAdapter(getMongoClient),
  session: { strategy: 'jwt', maxAge: 7 * 24 * 60 * 60 },
  pages: {
    signIn: '/login',
  },
  providers: [
    Credentials({
      name: 'credentials',
      credentials: {
        email: { label: 'Email', type: 'email' },
        password: { label: 'Password', type: 'password' },
      },
      authorize: authorizeCredentials,
    }),
    Google({
      clientId: process.env.GOOGLE_CLIENT_ID,
      clientSecret: process.env.GOOGLE_CLIENT_SECRET,
      account: keepNoTokens,
    }),
    GitHub({
      clientId: process.env.GITHUB_CLIENT_ID,
      clientSecret: process.env.GITHUB_CLIENT_SECRET,
      account: keepNoTokens,
    }),
  ],
  callbacks: {
    async signIn({ user, account, profile }) {
      if (account && account.provider !== 'credentials') {
        // Refuse before anything is stored: no account is linked or created
        // for an OAuth email its provider has not verified.
        const verified = await oauthEmailVerified(
          account.provider,
          user?.email,
          profile as Record<string, unknown> | undefined,
          account.access_token
        );
        if (!verified || !user.email) {
          console.warn(`OAuth sign-in refused: ${account.provider} did not verify the email`);
          return false;
        }
        if (!(await oauthAccountAllowed(user.email))) {
          console.warn(`OAuth sign-in refused: registration is closed (${account.provider})`);
          return false;
        }
      }
      if (account && account.provider !== 'credentials' && user?.id) {
        // Auto-verify OAuth users (the provider confirmed the email above).
        // Non-essential: never block an otherwise-valid OAuth login on a DB hiccup.
        try {
          await connectDB();
          // `emailVerified: null` matches both null (adapter default) and missing,
          // and excludes already-verified users (a Date), so this is idempotent.
          await User.updateOne(
            { _id: user.id, emailVerified: null },
            { $set: { emailVerified: new Date() } }
          );
        } catch (err) {
          console.error('OAuth emailVerified update failed:', err);
        }
      }
      return true;
    },
    async jwt({ token, user, trigger, session: updateData }) {
      if (user) {
        token.id = user.id!;
        // On sign-in, check if user has accepted ToS
        await connectDB();
        const dbUser = await User.findById(user.id).select('tosAcceptedAt').lean();
        token.tosAccepted = !!(dbUser && 'tosAcceptedAt' in dbUser && dbUser.tosAcceptedAt);
      }
      if (trigger === 'update') {
        // Client called update({ tosAccepted: true }) after consent
        if (updateData?.tosAccepted) {
          // Verify against DB before trusting client claim
          await connectDB();
          const dbUser = await User.findById(token.id).select('tosAcceptedAt').lean();
          token.tosAccepted = !!(dbUser && 'tosAcceptedAt' in dbUser && dbUser.tosAcceptedAt);
        }
      }
      if (token.tosAccepted === undefined) {
        // Migration: pre-consent JWT lacks the field entirely
        await connectDB();
        const dbUser = await User.findById(token.id).select('tosAcceptedAt').lean();
        token.tosAccepted = !!(dbUser && 'tosAcceptedAt' in dbUser && dbUser.tosAcceptedAt);
      }
      return token;
    },
    async session({ session, token }) {
      if (token.id) {
        session.user.id = token.id;
      }
      session.user.tosAccepted = !!token.tosAccepted;
      // Derived here, not in the JWT, so revoking admin takes effect on the
      // next session read rather than waiting for the token to be reissued.
      // Compared server-side so ADMIN_EMAIL never reaches the client: the UI
      // needs to know whether to render the admin nav, not who the admin is.
      // This is a NAVIGATION hint only -- every admin route and page still
      // gates on requireAdmin (src/lib/admin-auth.ts), which is the real check.
      const adminEmail = process.env.ADMIN_EMAIL;
      session.user.isAdmin = !!adminEmail && session.user.email === adminEmail;
      return session;
    },
  },
});
