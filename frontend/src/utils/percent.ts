/** 99.996% must not read 100%. */
export const percent = (value: number) => (value === 100 ? '100%' : `${Math.min(99.99, value).toFixed(2)}%`);
