import { NextRequest, NextResponse } from 'next/server';
import bcrypt from 'bcryptjs';
import { z } from 'zod';
import { connectDB } from '@/lib/mongodb';
import { User } from '@/lib/models/user';
import { clientIp } from '@/lib/client-ip';
import { createRateLimiter, rateLimit } from '@/lib/rate-limit';
import { registrationOpen } from '@/lib/registration';
import { verifyTurnstile } from '@/lib/turnstile';
import { createToken } from '@/lib/auth-tokens';
import { sendEmail } from '@/lib/email/mailer';
import { verificationEmail } from '@/lib/email/templates';

const registerSchema = z.object({
  name: z.string().min(2).max(100),
  email: z.email(),
  password: z
    .string()
    .min(8, 'Password must be at least 8 characters')
    .max(100)
    .regex(
      /^(?=.*[A-Z])(?=.*\d)(?=.*[!@#$%^&*()_+\-=[\]{};':"\\|,.<>/?])/,
      'Password must contain at least one uppercase letter, one digit, and one special character'
    ),
  tosAccepted: z.literal(true, {
    message: 'You must accept the Terms of Service and Privacy Policy',
  }),
  turnstileToken: z.string().min(1, 'Verification challenge required'),
});

const limiter = createRateLimiter('register', 5, 60);

export async function POST(req: NextRequest) {
  if (!registrationOpen()) {
    return NextResponse.json(
      { error: 'Registration is currently disabled' },
      { status: 403 }
    );
  }

  const limited = await rateLimit(req, limiter, { failClosed: true });
  if (limited) return limited;

  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json(
      { error: 'Invalid JSON body' },
      { status: 400 }
    );
  }

  const parsed = registerSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { error: 'Validation failed', issues: parsed.error.issues },
      { status: 400 }
    );
  }

  const ip = clientIp(req.headers);
  const turnstileOk = await verifyTurnstile(parsed.data.turnstileToken, ip);
  if (!turnstileOk) {
    return NextResponse.json({ error: 'Verification challenge failed' }, { status: 400 });
  }

  try {
    await connectDB();

    const existingUser = await User.findOne({ email: parsed.data.email });
    if (existingUser) {
      return NextResponse.json(
        { error: 'Registration failed. If this email is already registered, please log in instead.' },
        { status: 400 }
      );
    }

    const hashedPassword = await bcrypt.hash(parsed.data.password, 12);
    const user = await User.create({
      name: parsed.data.name,
      email: parsed.data.email,
      password: hashedPassword,
      tosAcceptedAt: new Date(),
    });

    try {
      const token = await createToken(user._id.toString(), 'verify', 24 * 60 * 60);
      const url = `${process.env.NEXTAUTH_URL}/verify-email?token=${token}`;
      await sendEmail({ to: parsed.data.email, ...verificationEmail({ url }) });
    } catch (mailErr) {
      console.error('Verification email failed to send:', mailErr);
    }

    return NextResponse.json(
      {
        id: user._id.toString(),
        name: parsed.data.name,
        email: parsed.data.email,
      },
      { status: 201 }
    );
  } catch (err) {
    if (err && typeof err === 'object' && 'code' in err && err.code === 11000) {
      return NextResponse.json(
        { error: 'Registration failed. If this email is already registered, please log in instead.' },
        { status: 400 }
      );
    }
    return NextResponse.json(
      { error: 'Internal server error' },
      { status: 500 }
    );
  }
}
