import { randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';
import { admin, ensureFeaturesRealm } from './helpers';

// The features realm is set up by every worker when the worker starts. On a fresh environment four workers
// start at the same moment. This file proves that the setup survives that start.

test('the features realm setup survives four callers that start at the same moment', async () => {
  // A realm of its own, so the test does not depend on what an earlier run left behind.
  const realm = `theme-test-features-race-${randomUUID().slice(0, 8)}`;
  try {
    const results = await Promise.allSettled(Array.from({ length: 4 }, () => ensureFeaturesRealm(realm)));
    const failures = results.flatMap((result) => (result.status === 'rejected' ? [String(result.reason)] : []));
    expect(failures, 'every caller finishes without an error').toEqual([]);
    const organizations = (await (await admin('/organizations', {}, realm)).json()) as { alias: string }[];
    expect(organizations.map((item) => item.alias), 'the sample organization exists once').toEqual(['sample-org']);
    const profile = (await (await admin('/users/profile', {}, realm)).json()) as { attributes: { name: string }[] };
    expect(profile.attributes.filter((item) => item.name === 'city'), 'the select field exists once').toHaveLength(1);
  } finally {
    await admin('', { method: 'DELETE' }, realm);
  }
});
