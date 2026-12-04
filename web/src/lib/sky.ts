export function polarToXy(azDeg: number, elDeg: number, radius: number): { x: number; y: number } {
  const distance = ((90 - elDeg) / 90) * radius;
  const az = (azDeg * Math.PI) / 180;
  return { x: distance * Math.sin(az), y: -distance * Math.cos(az) };
}
