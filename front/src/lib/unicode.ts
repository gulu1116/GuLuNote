// Count Unicode code points like the server, without allocating an array for the document.
export function codePointLength(text: string) {
  if (!/[\ud800-\udbff]/.test(text)) return text.length;
  let count = 0;
  for (let i = 0; i < text.length; count++)
    i += text.codePointAt(i)! > 0xffff ? 2 : 1;
  return count;
}
