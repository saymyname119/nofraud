const reasons: Record<string, string> = {
  CARD_DETAILS: 'Card details',
  DEVICE_TYPE: 'Device type',
  EMAIL_DOMAIN: 'Email domain',
  PAYMENT_HISTORY: 'Payment history',
  RELATIVE_AMOUNT: 'Amount vs. past payments',
  NO_POSITIVE_DRIVERS: 'No positive model contributions',
  VELOCITY_HIGH: 'Recent payment activity',
  AMOUNT_ANOMALY: 'Transaction amount',
  NEW_DEVICE: 'Device information',
  NEW_EMAIL_DOMAIN: 'Email domain',
  RAPID_REPEAT: 'Payment timing',
  NOVEL_PATTERN: 'Transaction pattern',
};

export function reasonLabel(code: string) {
  return reasons[code] ?? code.replaceAll('_', ' ');
}

export function formatRisk(score: number) {
  if (score > 0 && score < 0.0001) return '<0.01%';
  if (score < 1 && score > 0.9999) return '>99.99%';
  return score.toLocaleString('en-IN', { style: 'percent', maximumFractionDigits: 2 });
}
