-- Restore builds a separate generation before switching the active library.
-- Limit the application account to GuLuNote's restore database namespace.
GRANT ALL PRIVILEGES ON `gulunote\_restore\_%`.* TO 'gulunote'@'%';
