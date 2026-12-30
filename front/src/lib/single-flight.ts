// 只共享进行中的操作。后来的调用等待同一个结果，完成或失败后允许重新发起。
export function singleFlight<A extends unknown[], T>(start: (...args: A) => Promise<T>) {
  let active: Promise<T> | undefined;
  function run(...args: A) {
    return active ??= start(...args).finally(() => {
      active = undefined;
    });
  }
  run.pending = () => !!active;
  return run;
}
