/** plural(1, 'monitor') is "1 monitor", plural(2, 'monitor') is "2 monitors". */
export const plural = (count: number, noun: string) => `${count.toLocaleString()} ${noun}${count === 1 ? '' : 's'}`;
