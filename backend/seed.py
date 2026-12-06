import asyncio
from datetime import time
from sqlalchemy import select, delete
from database import async_session_maker, init_db
from models import (
    Room, RoomAmenity, Schedule, Review, BlogPost, User, UserRole,
    Studio, Service, PromoCode,
)
from auth import hash_password
from services.room_service import recalc_room_rating
from seed_data import (
    BLOG_POSTS_DATA, PROMOS_DATA, ROOMS_DATA, SERVICES_DATA, STUDIOS_DATA,
)

# тестовый админ для входа в админку
ADMIN_EMAIL = "admin@space.ru"
ADMIN_PASSWORD = "admin123"


async def seed_database():
    await init_db()
    async with async_session_maker() as session:
        # Удаляем только старые демонстрационные отзывы из сида.
        # Все отзывы с привязкой к клиенту или брони сохраняются.
        demo_rooms = select(Room.id).where(Room.name.in_(["Moody", "Loft North"]))
        await session.execute(delete(Review).where(
            Review.room_id.in_(demo_rooms),
            Review.user_id.is_(None),
            Review.booking_id.is_(None),
            Review.author_name.in_(["Ольга П.", "Илья Р.", "Ксения М.", "Дмитрий С."])
        ))
        # 0. Студии (Studios)
        studios_map = {}
        for s_name, s_info in STUDIOS_DATA.items():
            s_res = await session.execute(select(Studio).where(Studio.name == s_name))
            studio = s_res.scalar_one_or_none()
            if not studio:
                studio = Studio(
                    name=s_name,
                    city=s_info["city"],
                    address=s_info["address"],
                    metro=s_info["metro"],
                    phone=s_info["phone"],
                    email=s_info["email"],
                    description=s_info["description"]
                )
                session.add(studio)
                await session.flush()
                print(f"[OK] Добавлена студия: {s_name}")
            else:
                studio.city = s_info["city"]
                studio.address = s_info["address"]
                studio.metro = s_info["metro"]
                studio.phone = s_info["phone"]
                studio.email = s_info["email"]
                studio.description = s_info["description"]
                await session.flush()
                print(f"[OK] Обновлена студия: {s_name}")
            studios_map[s_name] = studio

        # 0.1 Каталог платных услуг (Services)
        for s_name, s_cat, s_price, s_hourly, s_desc in SERVICES_DATA:
            chk = await session.execute(select(Service).where(Service.name == s_name))
            if not chk.scalar_one_or_none():
                session.add(Service(
                    name=s_name,
                    category=s_cat,
                    price=s_price,
                    is_per_hour=s_hourly,
                    description=s_desc
                ))
                print(f"[OK] Добавлена услуга: {s_name} ({s_price} руб)")

        # 0.2 Промокоды (PromoCodes)
        for p_code, p_pct, p_max, p_uses in PROMOS_DATA:
            p_chk = await session.execute(select(PromoCode).where(PromoCode.code == p_code))
            if not p_chk.scalar_one_or_none():
                session.add(PromoCode(
                    code=p_code,
                    discount_percent=p_pct,
                    max_discount=p_max,
                    max_uses=p_uses
                ))
                print(f"[OK] Добавлен промокод: {p_code} (-{p_pct}%)")

        # 1. Залы
        for data in ROOMS_DATA:
            query = select(Room).where(Room.name == data["name"])
            result = await session.execute(query)
            existing_room = result.scalar_one_or_none()

            target_studio = studios_map.get(data.get("studio_name"))
            studio_id = target_studio.id if target_studio else None

            if existing_room:
                # Обновляем поля существующего зала (адрес, район, фото, студия)
                existing_room.studio_id = studio_id
                existing_room.category = data.get("category", "Фотостудия")
                existing_room.metro = data.get("metro", "Ленинский р-н")
                existing_room.address = data.get("address", "Ростов-на-Дону, ул. Большая Садовая, 47")
                existing_room.area = data.get("area", 80)
                existing_room.price_per_hour = data["price_per_hour"]
                existing_room.capacity = data["capacity"]
                existing_room.image_url = data["image_url"]
                existing_room.description = data["description"]

                # Проверяем и добавляем отзывы, если их нет
                r_chk = await session.execute(select(Review).where(Review.room_id == existing_room.id))
                curr_reviews = r_chk.scalars().all()
                if not curr_reviews and data.get("reviews"):
                    for rev in data["reviews"]:
                        session.add(Review(
                            room_id=existing_room.id,
                            author_name=rev["author_name"],
                            rating=rev["rating"],
                            text=rev["text"]
                        ))
                await session.flush()
                await session.commit()
                await recalc_room_rating(session, existing_room.id)
                print(f"[OK] Обновлен зал: {data['name']} ({data.get('category')}, {data.get('metro')})")
                continue

            room = Room(
                studio_id=studio_id,
                name=data["name"],
                category=data.get("category", "Фотостудия"),
                metro=data.get("metro", "Ленинский р-н"),
                address=data.get("address", "Ростов-на-Дону, ул. Большая Садовая, 47"),
                area=data.get("area", 80),
                rating=0.0,
                reviews_count=0,
                description=data["description"],
                price_per_hour=data["price_per_hour"],
                capacity=data["capacity"],
                image_url=data["image_url"],
                is_active=True
            )

            for amenity_name in data["amenities"]:
                room.amenities.append(RoomAmenity(name=amenity_name))

            for day in range(7):
                room.schedules.append(
                    Schedule(
                        day_of_week=day,
                        open_time=time(hour=9, minute=0),
                        close_time=time(hour=22, minute=0)
                    )
                )

            for rev in data.get("reviews", []):
                room.reviews.append(
                    Review(
                        author_name=rev["author_name"],
                        rating=rev["rating"],
                        text=rev["text"]
                    )
                )

            session.add(room)
            await session.flush()
            await session.commit()
            await recalc_room_rating(session, room.id)
            print(f"[OK] Добавлен зал: {data['name']} ({data.get('category')}, {data.get('metro')})")

        # 2. Статьи блога
        for post_data in BLOG_POSTS_DATA:
            p_res = await session.execute(select(BlogPost).where(BlogPost.title == post_data["title"]))
            existing_post = p_res.scalar_one_or_none()
            if existing_post:
                existing_post.image_url = post_data["image_url"]
                existing_post.category = post_data["category"]
                existing_post.read_time = post_data["read_time"]
                existing_post.description = post_data["description"]
                existing_post.is_featured = post_data["is_featured"]
                continue

            post = BlogPost(
                title=post_data["title"],
                category=post_data["category"],
                read_time=post_data["read_time"],
                description=post_data["description"],
                image_url=post_data["image_url"],
                is_featured=post_data["is_featured"]
            )
            session.add(post)
            print(f"[OK] Добавлена статья блога: {post_data['title']}")

        # 3. Администратор
        a_res = await session.execute(select(User).where(User.email == ADMIN_EMAIL))
        if not a_res.scalar_one_or_none():
            session.add(User(
                email=ADMIN_EMAIL,
                hashed_password=hash_password(ADMIN_PASSWORD),
                full_name="Администратор",
                role=UserRole.ADMIN
            ))
            print(f"[OK] Добавлен администратор: {ADMIN_EMAIL}")

        await session.commit()
        print("\nБаза успешно наполнена данными (Ростов-на-Дону, реальные рейтинги, локальные изображения).")

if __name__ == "__main__":
    asyncio.run(seed_database())
