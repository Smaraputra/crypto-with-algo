/** Whether strangers may create an account, by password or by Google and GitHub. */
export function registrationOpen(): boolean {
  return process.env.ALLOW_REGISTRATION === 'true';
}
