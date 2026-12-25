/** What Snoomp concludes from its own checks (services/findings.py). A person can confirm or correct it. */
export interface Finding { cause: string | null; text: string }

interface Explained { cause: string | null; finding?: Finding | null }

/** "Network", "Probably network" or, without a likely cause, "Cause not clear". */
export const causeOf = ({ cause, finding }: Explained) => cause ?? (finding?.cause ? `Probably ${finding.cause.toLowerCase()}` : 'Cause not clear');
