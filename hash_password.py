from argon2 import PasswordHasher

ph = PasswordHasher()

password = input("Enter Master Admin password: ")

hashed_password = ph.hash(password)

print("\nYour password hash:")
print(hashed_password)