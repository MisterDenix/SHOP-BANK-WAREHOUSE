# Розгортання системи
1. перебуваючи в активній сесії AWS Academy Learner Lab перейдіть у aws shell
2. склонуйте репозиторій
- `git clone https://github.com/MisterDenix/SHOP-BANK-WAREHOUSE.git`
3. перейдіть всередину репозиторія 
- `cd SHOP-BANK-WAREHOUSE`
4. додайте файл .env 
- файл має включати в собі такі змінні (це приклад)
- - REGION=
- - OWNER_IP=айпі з якого бажаєте заходити в інстанси
- - RDS_ENGINE_NAME="mysql"
- - DB_USER=
- - DB_PASS=
- - KEY_NAME= назва .pem файлу-ключа
- - STATE_FILE=".state.env"
- - BRANCH="main"
- - REPO_URL="https://github.com/MisterDenix/SHOP-BANK-WAREHOUSE.git"
- - PROJECT_PREFIX=
5. запустіть розгортання 
- `bash up.sh`

# Згортання  системи
1. Знаходячись в корені репозиторія 
- `bash down.sh` 

## Запуск тестових сценаріїв
Усі сценарії знаходяться в директорії `scenarios/` та використовують змінні з `.state.env`