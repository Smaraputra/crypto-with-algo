/**
 * Writes text to a stream and resolves once the stream has handed all of it on.
 *
 * Node writes to pipes asynchronously, so `console.log` followed by `process.exit` cuts piped output
 * short (2026-11-19, the trader CLI on the VPS: 65,536 to 196,608 of 252,671 bytes). A caller that
 * ends with `process.exit` awaits this first.
 *
 * A stream error rejects the promise. The 'error' event the stream emits after the failed write is
 * absorbed, so a reader that went away (EPIPE) does not end the process with an uncaught error.
 */
export function writeFully(text: string, stream: NodeJS.WritableStream = process.stdout): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    const onError = (err: Error) => reject(err);
    stream.once('error', onError);
    stream.write(text, (err?: Error | null) => {
      if (err) {
        // The listener stays: it absorbs the 'error' event that follows this callback.
        reject(err);
        return;
      }
      stream.removeListener('error', onError);
      resolve();
    });
  });
}
